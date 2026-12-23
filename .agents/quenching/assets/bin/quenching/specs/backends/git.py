"""The `git` backend — specs as files on a dedicated branch of the code repository's remote.

The branch (`quenching` by default) holds one canonical document per spec and nothing derived:

    specs/<id>.md          an open spec (`plans`)
    specs/archive/<id>.md  an archived spec (`archive`)
    specs/.next-id         the next ID to allocate when no tracker owns identity
    quenching.json         the specs-axis configuration, under the `specs` namespace

Nothing is ever checked out. Reads are `git ls-tree` plus one `git cat-file --batch` over the
remote-tracking ref, with the clone's unsent writes laid over it. A write builds ONE local pending
commit (`refs/quenching/pending/<branch>`, shared by every worktree of the clone, never pushed)
with a throwaway index and moves that ref by compare-and-swap (`update-ref <new> <old>`), with no
fetch; the remote sees it only at a sync. A lost compare-and-swap re-applies the SAME semantic operation,
never a text merge, and a document that changed under the caller refuses as a stale write
instead of being overwritten.

Every mutation of the pending ref and of the branch funnels through `_store`, the name the
read-only guard (`read_only`) blocks."""
from __future__ import annotations

import hashlib
import json
import os
import random
import subprocess
import tempfile
import time
import zlib
from datetime import datetime

from quenching.common import identity
from quenching.common.cache import cache_path
from quenching.common.config import find_repo_root
from quenching.common.git import (real_git_path, remember_remote_absent, remember_remote_url,
                                   remembered_remote_url, remote_known_absent)
from quenching.common.leak import guard_store_write, patterns, scan_text, store_refusal
from quenching.common.remote import without_credentials
from quenching.specs.backends.base import (BackendRefusal, SpecBackend, artifact_owner,
                                           check_artifact)
from quenching.specs.backends.lean_cache import LeanCache, lean_key
from quenching.specs import activity
from quenching.specs.parse.epics import presentation_level
from quenching.specs.parse import PHASES, derive_info, derive_labels, resolve_one
from quenching.specs.parse.fields import set_frontmatter_record


STORE_BRANCH = "quenching"
DEFAULT_REMOTE = "origin"
SPECS_DIR = "specs"
PHASE_DIRS = {"plans": "specs", "archive": "specs/archive"}
ARTIFACTS_DIR = "specs/artifacts"
COUNTER_PATH = "specs/.next-id"
CONFIG_PATH = "quenching.json"
LOCATOR_PREFIX = "quenching:"
COMMIT_PREFIX = "[skip ci] specs:"
FETCH_TTL_S = 30
TIP_MEMO_S = 1.0   # one read pass resolves the tip once; a longer-lived process re-reads it
MAX_ATTEMPTS = 5
CACHE_VERSION = 1
GIT_TIMEOUT_S = 120
GIT_NO_ANSWER = 127   # git did not run, or ran past the timeout
NO_FETCH_ENV = "QUENCHING_SPECS_NO_FETCH"
PENDING_PREFIX = "refs/quenching/pending/"

# A push the remote turned down because someone else moved the branch first — the one failure
# that is retried. Anything else (auth, network, a protected branch) refuses at once.
# A push that fails on a large repository (the remote hangs up or the POST buffer is too small).
_TRANSPORT_MARKERS = ("http.postBuffer", "RPC failed", "hung up unexpectedly", "curl 55", "curl 56",
                      "curl 65", "unable to rewind rpc post data")
_TRANSPORT_CONFIG = ("-c", "http.postBuffer=1048576000", "-c", "http.version=HTTP/1.1")
_RETRIED_LINE = "quenching: retried once with http.postBuffer=1048576000, http.version=HTTP/1.1"

_REJECTED_MARKERS = ("[rejected]", "non-fast-forward", "fetch first", "stale info",
                     "cannot lock ref", "failed to update ref", "is at ")


def _refusal(code: str, message: str, **extra) -> BackendRefusal:
    return BackendRefusal({"code": code, "exit": 2, "message": message, **extra})


def stale_write_refusal(spec_id: int, expected: str, actual: str | None) -> BackendRefusal:
    """The document changed on the branch after the caller read it."""
    return _refusal(
        "sp-git-stale-write",
        f"spec {spec_id} changed on branch '{STORE_BRANCH}' after it was read — expected blob "
        f"{expected[:12]}, found {(actual or 'none')[:12]}; re-read the spec and reapply the "
        "change instead of merging two documents automatically",
        id=spec_id, expectedBlob=expected, actualBlob=actual,
        remedy="re-read the spec and reapply the change")


def conflict_refusal(conflicts: list[dict]) -> BackendRefusal:
    """The same spec changed locally and on the remote since the pending writes were based."""
    named = "; ".join(f"spec {c['id']}: local blob {(c['localBlob'] or 'none')[:12]}, remote blob "
                      f"{(c['remoteBlob'] or 'none')[:12]}" for c in conflicts)
    return _refusal(
        "sp-git-stale-write",
        f"unsent local writes conflict with branch '{STORE_BRANCH}' — {named}; recover the local "
        "text with `git cat-file -p <local blob>`, then discard it with `cq specs push --drop <id>` "
        "and reapply the change on the remote document",
        conflicts=conflicts, ids=[c["id"] for c in conflicts],
        remedy="recover the local text, then `cq specs push --drop <id>`")


def blocked_write_refusal(ids: list[int], conflicts: list[dict]) -> BackendRefusal:
    """A local write to specs the remote changed, while the pending writes cannot move onto the
    new tip because OTHER specs conflict: the written specs are named, the blockers beside them."""
    blocking = [c["id"] for c in conflicts]
    return _refusal(
        "sp-git-stale-write",
        f"spec(s) {', '.join(map(str, ids))} changed on branch '{STORE_BRANCH}' since the unsent "
        "local writes were based, and those writes cannot move onto the new tip while spec(s) "
        f"{', '.join(map(str, blocking))} conflict — nothing was written; resolve that conflict "
        "first (`git cat-file -p <local blob>`, then `cq specs push --drop <id>`), then reapply "
        "this change",
        ids=ids, blockedBy=blocking, conflicts=conflicts,
        remedy="resolve the conflicting specs with `cq specs push --drop <id>`, then reapply")


def _spec_id(path: str) -> int | None:
    """The spec a store path belongs to: `specs/<id>.md` and `specs/archive/<id>.md` are one."""
    for phase_dir in PHASE_DIRS.values():
        rest = path[len(phase_dir) + 1:] if path.startswith(phase_dir + "/") else ""
        if rest.endswith(".md") and rest[:-3].isdigit() and "/" not in rest:
            return int(rest[:-3])
    return None


def _spec_paths(spec_id: int) -> tuple[str, ...]:
    return tuple(f"{phase_dir}/{spec_id}.md" for phase_dir in PHASE_DIRS.values())


def _path_owner(path: str) -> int | None:
    """The spec a store path belongs to: one of its two documents, or anything under its
    artifact subtree. `_handoffs` and every other path belong to no spec."""
    spec_id = _spec_id(path)
    if spec_id is not None:
        return spec_id
    rest = path[len(ARTIFACTS_DIR) + 1:] if path.startswith(ARTIFACTS_DIR + "/") else ""
    owner = rest.split("/", 1)[0]
    return int(owner) if owner.isdigit() else None


def _owned_paths(spec_id: int, *sources) -> set[str]:
    """Every path the spec owns across the given path sets — the two documents plus the whole
    artifact subtree. This is the one authority the replay, the late-write rescue and the
    conflict judgement share: a path outside it is somebody else's drift."""
    documents = set(_spec_paths(spec_id))
    prefix = f"{ARTIFACTS_DIR}/{spec_id}/"
    return {path for paths in sources for path in paths
            if path in documents or path.startswith(prefix)}


class _Blob(str):
    """A change value that is already an object in the store: written by sha, never re-hashed."""


def _cache_path(key: str) -> str:
    digest = hashlib.sha256(key.encode()).hexdigest()[:32]
    return cache_path("git", f"{digest}.json")


_UNSET = object()


class GitBackend(SpecBackend):
    """Specs on a git branch, written by plumbing and read from the remote-tracking ref.

    `mirror_dir` selects the read-only mode: objects and refs live in a bare repository there,
    fetched from the target's remote URL, so a reader never writes into the target's `.git`."""

    name = "git"

    def __init__(self, repo_root: str, remote: str = DEFAULT_REMOTE,
                 branch: str = STORE_BRANCH, mirror_dir: str | None = None,
                 remote_url: str | None = None, card=_UNSET) -> None:
        self.repo_root = os.path.abspath(repo_root)
        self.remote = remote
        self.branch = branch
        self.mirror_dir = os.path.abspath(mirror_dir) if mirror_dir else None
        self.read_only = self.mirror_dir is not None
        self.remote_url = remote_url
        self.tracking_ref = f"refs/remotes/{remote}/{branch}"
        self.pending_ref = f"{PENDING_PREFIX}{branch}"
        self._fetched_at: float | None = None
        self._snapshots: dict[str, dict[str, str]] = {}
        self._blob_text: dict[str, str] = {}
        self._parents: dict[str, str | None] = {}
        self._trees: dict[str, str] = {}
        self._objdir: str | None = None
        self._hash_name: str | None = None
        self._listings: dict[str, dict[str, tuple[str, str]]] = {}
        self._written: tuple[str | None, str | None] | None = None
        self._keep_memo = False
        self._memo_own = False          # the memo was left by this process's own local write
        self._shown: dict[tuple[str, str], bytes] = {}
        self._idents: dict[str, tuple[int, str]] = {}
        self._seen_pending: tuple[str | None] | None = None
        cache_key = f"{self.mirror_dir or self.repo_root}\0{remote}\0{branch}"
        self._cache_file = _cache_path(cache_key)
        # The card client: `_UNSET` resolves it from the configuration on first use, `None`
        # means "no card", and a client object is used as given (tests, migration).
        self._card_client = card
        self.last_sync: dict | None = None
        self._writer_id: str | None = None
        self._actor_memo: tuple[str | None, dict] | None = None

    # -- the card -------------------------------------------------------------- #
    def card(self):
        """The configured card client, or None when this repository keeps no card."""
        if self._card_client is not _UNSET:
            return self._card_client                # injected (tests, migration): used as given
        if self.read_only:
            return None
        # Resolved from the configuration on EVERY call and never memoized: this backend lives
        # as long as the process (`_STORES`), and a client kept from the first call would keep
        # writing cards after the branch's `card.provider` was set to `none` (spec 2277).
        from quenching.specs import cards          # deferred: cards imports the trackers
        return cards.resolve_card_client(self.repo_root)

    def read_card(self, number: int) -> dict:
        """`{title, body, closed}` of an existing tracker item, for `new --card <n>`."""
        client = self.card()
        if client is None:
            raise _refusal("sp-card-none", "no card provider is configured, so there is no "
                           "issue or work item to adopt; set `card` in the branch config")
        return client.read(int(number))

    def _card_transitions(self, pairs: list[tuple[dict, dict]],
                          unresolved: dict | None = None,
                          member_states: dict[str, list[dict]] | None = None,
                          force: set[str] | None = None) -> list[dict]:
        """One request per spec whose lifecycle facts changed — after the store was pushed, so
        a tracker failure never undoes the document and never turns the push into a failure: it
        is returned, one `sp-card-failed` entry per spec, for the caller to report beside it.
        `unresolved` is the refusal of a card client that could not be resolved: every
        transition fails with it as its cause, and no request is made.

        `member_states` maps a composite id to its derived member rows; `force` names the
        composites whose member changed under them, which have no lifecycle change of their
        own but still need the card to follow."""
        from quenching.specs import cards
        client = None if unresolved else self.card()
        if client is None and not unresolved:
            return []
        failures = []
        force = force or set()
        for old, new in pairs:
            sid = str(new["id"])
            rows = (member_states or {}).get(sid)
            if sid not in force and cards.lifecycle_key(old, rows) == \
                    cards.lifecycle_key(new, rows):
                continue
            cause = unresolved
            if client is not None:
                try:
                    client.update(cards.card_number(new), cards.card_state(new, rows))
                except BackendRefusal as exc:
                    cause = exc.err
            if cause:
                failures.append(cards.card_refusal(new["id"], "updated", cause).err)
        return failures

    # -- transport ------------------------------------------------------------ #
    def _base(self) -> list[str]:
        if self.mirror_dir:
            return ["git", "--git-dir", self.mirror_dir]
        return ["git", "-C", self.repo_root]

    def _git(self, *argv: str, stdin: bytes | None = None,
             env: dict | None = None) -> tuple[int, bytes, str]:
        try:
            run = subprocess.run([*self._base(), *argv], input=stdin, capture_output=True,
                                 timeout=GIT_TIMEOUT_S, env=env)
        except (OSError, subprocess.SubprocessError) as exc:
            # A timeout names the whole command, and a mirror's fetch names its source by URL.
            return GIT_NO_ANSWER, b"", without_credentials(str(exc))
        return run.returncode, run.stdout, without_credentials(run.stderr.decode("utf-8", "replace"))

    def _git_ok(self, action: str, *argv: str, stdin: bytes | None = None,
                env: dict | None = None) -> bytes:
        code, out, err = self._git(*argv, stdin=stdin, env=env)
        if code != 0:
            raise _refusal("sp-git-failed", f"git failed while {action}: {err.strip() or code}",
                           action=action)
        return out

    def _fetch_source(self) -> str:
        if not self.mirror_dir:
            return self.remote
        if not self.remote_url:
            self.remote_url = remembered_remote_url(self.repo_root, self.remote) or ""
            if not self.remote_url:
                run = subprocess.run(["git", "-C", self.repo_root, "remote", "get-url", self.remote],
                                     capture_output=True, text=True, encoding="utf-8", errors="replace",
                                     timeout=GIT_TIMEOUT_S)
                self.remote_url = run.stdout.strip() if run.returncode == 0 else ""
                remember_remote_url(self.repo_root, self.remote, self.remote_url)
            if not self.remote_url:
                raise _refusal("sp-git-no-remote",
                               f"remote '{self.remote}' has no URL in {self.repo_root}")
        if not os.path.isdir(self.mirror_dir):
            os.makedirs(os.path.dirname(self.mirror_dir) or ".", exist_ok=True)
            subprocess.run(["git", "init", "--quiet", "--bare", self.mirror_dir],
                           capture_output=True, timeout=GIT_TIMEOUT_S, check=False)
        return self.remote_url

    def _fetch(self, resolve: bool = True) -> str | None:
        """One fetch of the store branch into the tracking ref; the tip, or None when the
        remote has no store branch yet. `resolve=False` skips reading the tip back, for a
        caller that resolves it together with the pending ref."""
        source = self._fetch_source()
        argv = ("fetch", "--quiet", "--no-tags", "--no-write-fetch-head",
                source, f"+refs/heads/{self.branch}:{self.tracking_ref}")
        code, _, err = self._git(*argv)
        absent = False
        if code not in (0, GIT_NO_ANSWER):
            # Only the exit code of `ls-remote --exit-code` is read, never git's sentence, which it
            # translates: 2 is a remote that answered without the branch.
            probe = self._git("ls-remote", "--exit-code", "--heads", source,
                              f"refs/heads/{self.branch}")[0]
            absent = probe == 2
            if probe == 0:
                # The remote answers and has the branch, so the fetch failed on this side: another
                # clone sharing this `.git` won the compare-and-swap on the tracking ref. One more
                # fetch rereads the ref; a second failure of any kind surfaces below.
                code, _, err = self._git(*argv)
        self._fetched_at = time.monotonic()
        if code != 0:
            if absent:
                self._git("update-ref", "-d", self.tracking_ref)
                self._touch_cache()
                return None
            raise _refusal("sp-git-fetch-failed",
                           f"could not fetch branch '{self.branch}' from '{self.remote}': "
                           f"{err.strip() or code}", remote=self.remote)
        self._touch_cache()
        return self._local_tip() if resolve else None

    def _local_tip(self) -> str | None:
        """The tracking tip. ONE `for-each-ref` also reads the pending ref beside it, kept in
        `_seen_pending` for `_heads`, and memoizes the pending commit's parent; a ref that is
        not a commit falls back to the peeling `rev-parse`."""
        refs = [self.tracking_ref] + ([] if self.read_only else [self.pending_ref])
        code, out, _ = self._git("for-each-ref",
                                 "--format=%(objectname) %(objecttype) %(refname) %(parent)",
                                 *refs)
        found: dict[str, str] = {}
        for line in out.decode().splitlines() if code == 0 else ():
            sha, kind, name, *parents = line.split(" ")
            if name not in refs:
                continue
            if kind != "commit":
                code = 1
                break
            found[name] = sha
            self._parents[sha] = parents[0] if parents and parents[0] else None
        if code != 0:
            code, out, _ = self._git("rev-parse", "--verify", "--quiet",
                                     f"{self.tracking_ref}^{{commit}}")
            return (out.decode().strip() or None) if code == 0 else None
        if not self.read_only:
            self._seen_pending = (found.get(self.pending_ref),)
        return found.get(self.tracking_ref)

    def has_local_ref(self) -> bool:
        return self._local_tip() is not None or self._pending() is not None

    def _pending(self) -> str | None:
        """The clone's pending commit, or None; a read-only mirror never has one."""
        if self.read_only:
            return None
        code, out, _ = self._git("rev-parse", "--verify", "--quiet",
                                 f"{self.pending_ref}^{{commit}}")
        return (out.decode().strip() or None) if code == 0 else None

    def _parent(self, commit: str) -> str | None:
        """A commit's first parent, memoized: a commit never changes, so it is asked once."""
        if commit not in self._parents:
            code, out, _ = self._git("rev-parse", "--verify", "--quiet", f"{commit}^1")
            self._parents[commit] = (out.decode().strip() or None) if code == 0 else None
        return self._parents[commit]

    def _show(self, action: str, fmt: str, commit: str) -> bytes:
        """One field of a commit, memoized: a commit never changes, so it is asked once."""
        if (commit, fmt) not in self._shown:
            self._shown[(commit, fmt)] = self._git_ok(action, "show", "-s", f"--format={fmt}", commit)
        return self._shown[(commit, fmt)]

    def _ops(self, commit: str | None) -> list[str]:
        """The operations a pending commit accumulated, from its message."""
        if commit is None:
            return []
        body = self._show("reading the pending message", "%B", commit).decode("utf-8", "replace").strip()
        body = body[len(COMMIT_PREFIX):] if body.startswith(COMMIT_PREFIX) else body
        return [op.strip() for op in body.split(";") if op.strip()]

    def _cache_fresh(self) -> bool:
        try:
            with open(self._cache_file, encoding="utf-8") as handle:
                value = json.load(handle)
        except (OSError, ValueError):
            return False
        return (isinstance(value, dict) and value.get("version") == CACHE_VERSION
                and isinstance(value.get("fetchedAt"), (int, float))
                and time.time() - value["fetchedAt"] <= FETCH_TTL_S)

    def _touch_cache(self) -> None:
        try:
            os.makedirs(os.path.dirname(self._cache_file), exist_ok=True)
            with open(self._cache_file, "w", encoding="utf-8") as handle:
                json.dump({"version": CACHE_VERSION, "fetchedAt": time.time()}, handle)
        except OSError:
            pass

    # A long-lived reader (the portal) sets this False and fetches on its own thread, so no
    # read ever waits on the network.
    fetch_on_read = True

    def index_signature(self) -> tuple[str | None, str | None]:
        """`(tip, pending)` as the refs stand, read without the network: it changes exactly when
        a read would see a different set of specs."""
        self._tip_memo = None
        return self._heads()

    def refresh_remote(self) -> None:
        """One fetch of the store branch, for a background caller; a refusal is swallowed."""
        try:
            self._fetch(resolve=False)
        except BackendRefusal:
            pass

    def _fetched_fresh(self) -> bool:
        return self._fetched_at is not None and time.monotonic() - self._fetched_at <= FETCH_TTL_S

    def _tip(self) -> str | None:
        """The tip a read sees: no fetch while this process fetched or wrote within the TTL or
        the cache is fresh, and none at all under `QUENCHING_SPECS_NO_FETCH` (the local ref as it
        stands). The tip is memoized for `TIP_MEMO_S` only, so one read pass resolves it once and
        a long-lived process (the portal) still sees a commit made outside it; any write clears
        the memo so the next read sees the new tip."""
        return self._heads()[0]

    def _heads(self) -> tuple[str | None, str | None]:
        """`(tip, pending)` under the same memo window as `_tip`."""
        memo = getattr(self, "_tip_memo", None)
        if memo is not None and time.monotonic() - memo[0] <= TIP_MEMO_S:
            return memo[1], memo[2]
        if not (self._fetched_fresh() or os.environ.get(NO_FETCH_ENV, "") not in ("", "0")
                or self._cache_fresh() or not self.fetch_on_read):
            self._fetch(resolve=False)
        self._seen_pending = None
        tip = self._local_tip()
        pending = self._seen_pending[0] if self._seen_pending else self._pending()
        self._tip_memo = (time.monotonic(), tip, pending)
        self._memo_own = False
        return tip, pending

    # -- the read model -------------------------------------------------------- #
    def _snapshot(self, tip: str | None) -> "_Tree":
        """Everything under `specs/`, and `quenching.json`, at `tip`: one `ls-tree`, texts loaded
        on demand."""
        if tip is None:
            return _Tree(self, {})
        if tip not in self._snapshots:
            listing = self._git_ok("listing the store tree", "ls-tree", "-r", "-z",
                                   "--full-tree", tip, "--", SPECS_DIR, CONFIG_PATH)
            blobs: dict[str, str] = {}
            for record in listing.split(b"\0"):
                if not record:
                    continue
                meta, path = record.split(b"\t", 1)
                _, kind, blob = meta.split(b" ")
                if kind == b"blob":
                    blobs[path.decode("utf-8")] = blob.decode()
            self._snapshots[tip] = blobs
        return _Tree(self, self._snapshots[tip])

    def _view(self) -> "_Tree":
        """What a read sees: the remote tip with the clone's pending writes laid over it. The
        replay is computed in memory and never moves the pending ref — reads never write."""
        tip, pending = self._heads()
        if pending is None:
            return self._snapshot(tip)
        return _Tree(self, self._replay(pending, tip)["view"])

    def _replay(self, pending: str, tip: str | None, drop: tuple = ()) -> dict:
        """The pending commit replayed onto `tip`, judged per spec ID.

        Returns `view` (the `specs/` listing a read sees), `changes` (path -> `_Blob` or None,
        relative to `tip`), `conflicts` (specs changed on both sides to different results; the
        view keeps the local document) and `remote` (spec IDs the remote changed since the
        pending base). `specs/.next-id` takes the larger value; `drop` discards those specs'
        local writes."""
        base = self._parent(pending)
        before = self._snapshot(base).blobs
        local = self._snapshot(pending).blobs
        remote = self._snapshot(tip).blobs
        view = dict(remote)
        changes: dict[str, str | None] = {}
        conflicts: list[dict] = []
        remote_ids = {_path_owner(p) for p in set(before) | set(remote)
                      if before.get(p) != remote.get(p)} - {None}
        touched = {p for p in set(before) | set(local) if before.get(p) != local.get(p)}
        for spec_id in sorted({_path_owner(p) for p in touched} - {None} - set(drop)):
            paths = _owned_paths(spec_id, before, local, remote)
            if spec_id in remote_ids and any(local.get(p) != remote.get(p) for p in paths):
                conflicts.append({"id": spec_id,
                                  "localBlob": next((local[p] for p in sorted(paths)
                                                     if p in local), None),
                                  "remoteBlob": next((remote[p] for p in sorted(paths)
                                                      if p in remote), None)})
            for path in sorted(paths):
                if local.get(path) != remote.get(path):
                    changes[path] = _Blob(local[path]) if path in local else None
        # A standalone artifact belongs to no spec and cannot conflict; it still has to reach
        # the view, or a write of one is invisible until the next sync and then lost.
        for path in sorted(touched):
            if path.startswith(ARTIFACTS_DIR + "/") and _path_owner(path) is None:
                changes[path] = _Blob(local[path]) if path in local else None
        # The activity feed is append-only and partitioned per writer: the local file wins as is
        # while the remote left it alone, and is merged by event id when it did not.
        for path in sorted(p for p in touched if activity.is_event_path(p) and p in local):
            merged = self._merged_events(before.get(path), local[path], remote.get(path))
            if merged is not None:
                changes[path] = merged
        if CONFIG_PATH in touched and CONFIG_PATH in local:
            merged = self._merged_config(before.get(CONFIG_PATH), local[CONFIG_PATH],
                                         remote.get(CONFIG_PATH))
            if merged is not None:
                changes[CONFIG_PATH] = merged
        if COUNTER_PATH in touched and COUNTER_PATH in local:
            mine, theirs = local[COUNTER_PATH], remote.get(COUNTER_PATH)
            texts = self._texts([b for b in (mine, theirs) if b])

            def value(blob):
                text = texts.get(blob, "").strip() if blob else ""
                return int(text) if text.isdigit() else 0
            if value(mine) > value(theirs):
                changes[COUNTER_PATH] = _Blob(mine)
        for path, blob in changes.items():
            if blob is None:
                view.pop(path, None)
            else:
                view[path] = str(blob)
        return {"view": view, "changes": changes, "conflicts": conflicts, "remote": remote_ids}

    def _texts(self, blobs: list[str]) -> dict[str, str]:
        """`blob -> text` through one `cat-file --batch` for whatever is not cached yet.
        Blobs are immutable, so the cache never needs invalidating."""
        missing = list(dict.fromkeys(b for b in blobs if b not in self._blob_text))
        if missing:
            out = self._git_ok("reading the store blobs", "cat-file", "--batch",
                               stdin="".join(f"{blob}\n" for blob in missing).encode())
            pos = 0
            for blob in missing:
                newline = out.index(b"\n", pos)
                size = int(out[pos:newline].split(b" ")[2])
                self._blob_text[blob] = out[newline + 1:newline + 1 + size].decode("utf-8")
                pos = newline + 1 + size + 1
        return {blob: self._blob_text[blob] for blob in blobs}

    @staticmethod
    def _path(phase: str, spec_id: int) -> str:
        return f"{PHASE_DIRS[phase]}/{spec_id}.md"

    @staticmethod
    def _index(snapshot: "_Tree") -> dict[int, tuple[str, str]]:
        """`id -> (phase, path)`; an open copy wins over an archived one of the same ID."""
        found: dict[int, tuple[str, str]] = {}
        for phase in ("archive", "plans"):
            prefix = PHASE_DIRS[phase] + "/"
            for path in snapshot:
                rest = path[len(prefix):] if path.startswith(prefix) else ""
                if "/" in rest or not rest.endswith(".md") or not rest[:-3].isdigit():
                    continue
                found[int(rest[:-3])] = (phase, path)
        return found

    @staticmethod
    def _descriptor(spec_id: int, phase: str, path: str) -> dict:
        return {"id": spec_id, "phase": phase, "folder": phase, "legacy": False,
                "path": LOCATOR_PREFIX + path}

    # -- the five primitives --------------------------------------------------- #
    def list_specs(self, phase: str | None = None, lean: bool = False) -> list[dict]:
        snapshot = self._view()
        index = self._index(snapshot)
        cache = None
        if lean:
            cache = LeanCache(self._lean_cache_dir())
            # Only blobs the cache has not derived yet are read: a warm listing loads no text.
            cold = [snapshot.blobs[path] for spec_phase, path in index.values()
                    if cache.get(lean_key(spec_phase, snapshot.blobs[path])) is None]
            if cold:
                self._texts(cold)
        rows = []
        for spec_id, (spec_phase, path) in index.items():
            if phase is not None and spec_phase != phase:
                continue
            row = self._descriptor(spec_id, spec_phase, path)
            if lean:
                blob = snapshot.blobs[path]
                key = lean_key(spec_phase, blob)
                fields = cache.get(key)
                if fields is None:
                    info = derive_info(row, snapshot[path][1])
                    fields = {"title": info["frontmatter"].get("title", ""),
                              "records": derive_labels(info),
                              "epic": info["frontmatter"].get("epic"),
                              "workItemType": info["frontmatter"].get("workItemType"),
                              "level": presentation_level(info)}
                    cache.put(key, fields)
                row.update({"title": fields["title"],
                            "state": "closed" if spec_phase == "archive" else "open",
                            "records": list(fields["records"]),
                            "epic": fields["epic"],
                            "workItemType": fields["workItemType"],
                            "level": fields["level"]})
            rows.append(row)
        if cache is not None:
            cache.save({lean_key(ph, snapshot.blobs[p]) for ph, p in index.values()})
        return sorted(rows, key=lambda r: (PHASES.index(r["phase"]), r["id"]))

    def _lean_cache_dir(self) -> str | None:
        """The git directory the `list --lean` cache sits in: untracked, shared by worktrees."""
        if self.mirror_dir:
            return self.mirror_dir if os.path.isdir(self.mirror_dir) else None
        code, out, _ = self._git("rev-parse", "--git-common-dir")
        path = real_git_path(self.repo_root, out.decode("utf-8", "replace").strip())
        return path if code == 0 and os.path.isdir(path) else None

    def read_spec(self, spec_id: str | int) -> tuple[dict | None, dict]:
        snapshot = self._view()
        # A second read in one process means a sweep (list --json, validate): load every text in
        # one batch instead of one `cat-file` per spec.
        self._reads = getattr(self, "_reads", 0) + 1
        if self._reads == 2:
            snapshot.preload()
        spec, err = resolve_one(self.list_specs(), spec_id)
        if err:
            return None, err
        blob, text = snapshot[spec["path"][len(LOCATOR_PREFIX):]]
        info = derive_info(spec, text)
        info["_git_blob"] = blob
        return info, {}

    def read_specs(self, spec_ids: list) -> dict[str, dict | None]:
        """N reads from ONE snapshot: one index, one batched blob load, no per-spec listing."""
        snapshot = self._view()
        index = self._index(snapshot)
        wanted = {str(s): index.get(int(s)) if str(s).isdigit() else None for s in spec_ids}
        snapshot._backend._texts([snapshot.blobs[p[1]] for p in wanted.values() if p])
        out: dict[str, dict | None] = {}
        for key, hit in wanted.items():
            if hit is None:
                out[key] = None
                continue
            blob, text = snapshot[hit[1]]
            info = derive_info(self._descriptor(int(key), hit[0], hit[1]), text)
            info["_git_blob"] = blob
            out[key] = info
        return out

    def write_spec(self, info: dict, text: str) -> None:
        self.write_specs([(info, text)])

    def write_specs(self, items: list[tuple[dict, str]]) -> None:
        """Replace N documents in ONE local pending write — the batch a triage writes its
        priorities with; the remote sees it at the next sync.

        Each item is checked against the blob its `info` was read at, on every attempt: a
        document that changed under the caller refuses the whole batch."""
        items = [(info, guard_store_write(text, self.repo_root, info.get("text"), BackendRefusal))
                 for info, text in items]

        def apply(snapshot):
            index = self._index(snapshot)
            changes: dict[str, str | None] = {}
            for info, text in items:
                spec_id = int(info["id"])
                if spec_id not in index:
                    raise _refusal("sp-unknown-id", f"no spec with id '{spec_id}' on branch "
                                   f"'{self.branch}'", id=spec_id)
                path = index[spec_id][1]
                blob, current = snapshot[path]
                expected = info.get("_git_blob")
                if expected and blob != expected:
                    raise stale_write_refusal(spec_id, expected, blob)
                if current != text:
                    changes[path] = text
            return changes, None

        ids = " ".join(str(int(info["id"])) for info, _ in items)
        blobs = self._store(apply, f"write {ids}", sync=False)
        for info, _ in items:
            for path, blob in blobs.items():
                if path.endswith(f"/{int(info['id'])}.md"):
                    info["_git_blob"] = blob

    def create_spec(self, phase: str, text: str, spec_id: int | str | None = None,
                    card: int | None = None, push: bool = True) -> str:
        """Store a new spec.

        With a card provider and no explicit ID, the card is created FIRST (one request) and
        its native number becomes the spec's ID. `card=<n>` adopts an existing tracker item
        instead: the document is written under that number, then the item is rewritten to the
        thin card. `spec_id` alone is the hook for an ID the caller already owns; with none of
        them the branch counter allocates one under the same compare-and-swap.

        `push=False` is the capture path: the document lands in the clone's local pending commit
        and the sync (`cq specs push`, `cq git push`, `cq git pr create`) sends it, so a creation
        costs no push. The default keeps the write-through contract the migration and the tests'
        fixtures rely on."""
        from quenching.specs import cards
        text = guard_store_write(text, self.repo_root, None, BackendRefusal)
        client = self.card()
        fresh = derive_info({"phase": phase}, text)
        adopting = card is not None
        created_card = False
        if adopting:
            if client is None:
                raise _refusal("sp-card-none", "--card needs a card provider; none is configured")
            spec_id = int(card)
        elif spec_id is None and client is not None:
            # Before the card: a refused identity or a sync that would refuse on an unrelated
            # pending conflict must leave no orphan card behind.
            self._guard_identity()
            self._guard_pending_conflicts()
            try:
                spec_id = client.create(cards.card_state(fresh))
            except BackendRefusal as exc:
                exc.err["message"] += " — the card is created first, so no spec was written"
                raise
            created_card = True
        if client is not None and spec_id is not None and (adopting or created_card):
            # The proof the spec owns a tracker item (`cards.spec_item` reads it): the store
            # cannot tell a spec created with a card from one created before the card was on.
            text = set_frontmatter_record(
                text, "card", {"number": int(spec_id), "provider": client.provider})
        try:
            try:
                locator = self._create(phase, text, spec_id, push)
            except BackendRefusal as exc:
                if not created_card or exc.err.get("code") != "sp-git-id-taken":
                    raise
                # The tracker's number is already a spec (a legacy archived one): the counter
                # gives the spec its next free id and the `card` record keeps the number.
                number = int(spec_id)
                text = set_frontmatter_record(
                    text, "card", {"number": number, "provider": client.provider})
                locator = self._create(phase, text, None, push)
                moved_id = int(locator.rsplit("/", 1)[1][:-3])
                moved = derive_info({"id": moved_id, "phase": phase}, text)
                try:
                    client.update(number, cards.card_state(moved))
                except BackendRefusal as card_exc:
                    raise cards.card_refusal(moved["id"], "pointed at its spec", card_exc.err)
                return locator
        except BackendRefusal as exc:
            if created_card and exc.err.get("code") != "sp-card-failed":
                closed = client.close_orphan(int(spec_id))
                tail = ("was already created and was closed as not planned" if closed else
                        "was already created and is now an orphan to close by hand")
                exc.err["message"] = f"{exc.err.get('message', '')}; the card #{spec_id} {tail}"
                exc.err["orphanCard"] = int(spec_id)
                exc.err["orphanClosed"] = bool(closed)
            raise
        if adopting:
            adopted = derive_info({"id": int(spec_id), "phase": phase}, text)
            try:
                client.update(int(spec_id), cards.card_state(adopted))
            except BackendRefusal as exc:
                raise cards.card_refusal(spec_id, "rewritten as a thin card", exc.err)
        return locator

    def _create(self, phase: str, text: str, spec_id: int | str | None, push: bool = True) -> str:
        allocated: dict[str, int] = {}

        def apply(snapshot):
            ids = set(self._index(snapshot))
            highest = max(ids, default=0)
            try:
                counter = int(snapshot.get(COUNTER_PATH, ("", ""))[1].strip())
            except ValueError:
                counter = highest + 1
            if spec_id is None:
                new_id = max(counter, highest + 1)
            else:
                new_id = int(spec_id)
                if new_id in ids:
                    raise _refusal("sp-git-id-taken", f"spec {new_id} already exists on branch "
                                   f"'{self.branch}'; nothing was written", id=new_id)
            allocated["id"] = new_id
            return {self._path(phase, new_id): text,
                    COUNTER_PATH: f"{max(counter, new_id + 1)}\n"}, None

        if push:
            self._store(apply, lambda: f"create {allocated['id']}")
        else:
            # A local pending write, like `write_specs`. `_store_local` never fetches, so the tip
            # is brought up to date here through the same TTL cache as any read: the id is
            # allocated over the remote's counter, and a clone that raced inside the cache window
            # is refused at the push, never overwritten.
            if not self.read_only:
                self._tip()
            self._store(apply, lambda: f"create {allocated['id']}", sync=False)
        return LOCATOR_PREFIX + self._path(phase, allocated["id"])

    def import_specs(self, items: list[tuple[int, str, str]],
                     config: dict | None = None) -> list[str]:
        """Write N documents under THEIR OWN IDs in ONE commit — the migration batch.

        `items` is `[(id, phase, text)]`. A document already on the branch with the same text
        and phase is left alone, so a re-run is a no-op; one that differs refuses the whole
        batch, because a migration must never overwrite what the branch already holds.
        `config`, when given, is the `specs` namespace written to the branch's
        `quenching.json` in the SAME commit. Returns the paths written."""
        items = [(spec_id, phase, guard_store_write(text, self.repo_root, None, BackendRefusal))
                 for spec_id, phase, text in items]

        def apply(snapshot):
            index = self._index(snapshot)
            changes: dict[str, str | None] = {}
            conflicts = []
            for spec_id, phase, text in items:
                dest = self._path(phase, spec_id)
                if spec_id in index:
                    held = index[spec_id][1]
                    if held == dest and snapshot[held][1] == text:
                        continue
                    conflicts.append(spec_id)
                    continue
                changes[dest] = text
            if conflicts:
                raise _refusal("sp-git-id-taken", "the branch already holds different "
                               f"documents for spec(s) {', '.join(map(str, conflicts))}; "
                               "nothing was written", ids=conflicts)
            if config is not None:
                rendered = json.dumps({"specs": config}, indent=2, ensure_ascii=False) + "\n"
                if self._config_text(snapshot) != rendered:
                    changes[CONFIG_PATH] = rendered
            if any(path != CONFIG_PATH for path in changes):
                try:
                    counter = int(snapshot.get(COUNTER_PATH, ("", ""))[1].strip())
                except ValueError:
                    counter = 0
                top = max([int(i) for i, _, _ in items] + list(index) + [0])
                changes[COUNTER_PATH] = f"{max(counter, top + 1)}\n"
            return changes, None

        written = self._store(apply, f"import {len(items)} specs")
        return sorted(path for path in written if path not in (COUNTER_PATH, CONFIG_PATH))

    def move_spec(self, info: dict, dest_phase: str) -> str:
        spec_id = int(info["id"])
        dest = self._path(dest_phase, spec_id)

        def apply(snapshot):
            index = self._index(snapshot)
            if spec_id not in index:
                raise _refusal("sp-unknown-id", f"no spec with id '{spec_id}' on branch "
                               f"'{self.branch}'", id=spec_id)
            path = index[spec_id][1]
            if path == dest:
                return {}, None
            return {path: None, dest: snapshot[path][1]}, None

        verb = "archive" if dest_phase == "archive" else "restore"
        self._store(apply, f"{verb} {spec_id}")
        return LOCATOR_PREFIX + dest

    # -- the artifact capability ----------------------------------------------- #
    @staticmethod
    def _artifact_path(spec_id: str | int | None, name: str) -> str:
        return f"{ARTIFACTS_DIR}/{artifact_owner(spec_id)}/{name}"

    @staticmethod
    def _artifact_prefix(spec_id: str | int | None) -> str:
        return f"{ARTIFACTS_DIR}/{artifact_owner(spec_id)}/"

    def _attached(self, spec_id: str | int | None) -> None:
        """An artifact with no spec to attach to is a typo, never a standalone one."""
        if spec_id is not None and self.read_spec(spec_id)[1]:
            raise _refusal("sp-unknown-id", f"no spec with id '{spec_id}' to attach the "
                           "artifact to", id=spec_id)

    def list_artifacts(self, spec_id: str | int | None = None) -> list[dict]:
        self._attached(spec_id)
        prefix = self._artifact_prefix(spec_id)
        rows = [{"spec": None if spec_id is None else int(spec_id),
                 "name": path[len(prefix):], "path": LOCATOR_PREFIX + path}
                for path in self._view() if path.startswith(prefix)]
        return sorted(rows, key=lambda row: row["name"])

    def read_artifact(self, spec_id: str | int | None, name: str) -> str:
        self._attached(spec_id)
        path = self._artifact_path(spec_id, name)
        snapshot = self._view()
        if path not in snapshot:
            raise _refusal("sp-artifact-unknown", f"no artifact '{name}' for "
                           f"{artifact_owner(spec_id)} on branch '{self.branch}'")
        try:
            return snapshot[path][1]
        except UnicodeDecodeError:
            # The API refuses to write one, but a hand-committed blob can still be there.
            raise _refusal("sp-artifact-binary", f"artifact '{name}' for "
                           f"{artifact_owner(spec_id)} is not UTF-8 text; the store carries "
                           "text artifacts only")

    def write_artifact(self, spec_id: str | int | None, name: str, text: str) -> str:
        """One local pending write, like a document: the next read sees it, the next sync
        sends it. The name and the size are refused before anything is hashed, and the
        text passes the same leak guard the document does."""
        self._attached(spec_id)
        check_artifact(name, text)
        path = self._artifact_path(spec_id, name)
        snapshot = self._view()
        previous = snapshot[path][1] if path in snapshot else None
        text = guard_store_write(text, self.repo_root, previous, BackendRefusal)
        owner = artifact_owner(spec_id)
        self._store(lambda view: ({path: text}, None), f"artifact {owner} {name}", sync=False)
        return LOCATOR_PREFIX + path

    def remove_artifact(self, spec_id: str | int | None, name: str) -> str:
        self._attached(spec_id)
        path = self._artifact_path(spec_id, name)
        if path not in self._view():
            raise _refusal("sp-artifact-unknown", f"no artifact '{name}' for "
                           f"{artifact_owner(spec_id)} on branch '{self.branch}'")
        owner = artifact_owner(spec_id)
        self._store(lambda view: ({path: None}, None), f"artifact {owner} {name}", sync=False)
        return LOCATOR_PREFIX + path

    # -- configuration on the branch ------------------------------------------ #
    def read_config(self) -> dict:
        """The `specs` namespace of the branch's `quenching.json`, or {} when absent."""
        text = self._config_at(self._tip(), self._pending())
        if text is None:
            return {}
        try:
            value = json.loads(text)
        except ValueError:
            return {}
        specs = value.get("specs") if isinstance(value, dict) else None
        return specs if isinstance(specs, dict) else {}

    def _config_text(self, _snapshot=None) -> str | None:
        """The raw `quenching.json` at the current tracking tip, an unsent local edit laid over
        it, or None."""
        memo = getattr(self, "_tip_memo", None)
        if memo is not None and time.monotonic() - memo[0] <= TIP_MEMO_S:
            tip, pending = memo[1], memo[2]
        else:
            self._seen_pending = None
            tip = self._local_tip()
            pending = self._seen_pending[0] if self._seen_pending else self._pending()
        return self._config_at(tip, pending)

    def _config_at(self, tip: str | None, pending: str | None) -> str | None:
        if pending:
            mine = self._snapshot(pending).blobs.get(CONFIG_PATH)
            was = self._snapshot(self._parent(pending)).blobs.get(CONFIG_PATH)
            if mine and mine != was:
                theirs = self._snapshot(tip).blobs.get(CONFIG_PATH)
                held = str(self._merged_config(was, mine, theirs) or theirs)
                return self._texts([held])[held]
        if tip is None:
            return None
        code, out, _ = self._git("cat-file", "blob", f"{tip}:{CONFIG_PATH}")
        return out.decode("utf-8") if code == 0 else None

    def write_config(self, specs_namespace: dict) -> None:
        """Replace the branch's `quenching.json` with `{"specs": specs_namespace}`."""
        text = json.dumps({"specs": specs_namespace}, indent=2, ensure_ascii=False) + "\n"
        self._store(lambda snapshot: ({CONFIG_PATH: text}, None), "configure")

    def update_config(self, apply) -> None:
        """Rewrite the `specs` namespace of the branch's `quenching.json` as `apply(specs)`,
        keeping every other key; a pending write like a spec's."""
        def change(snapshot):
            held = snapshot[CONFIG_PATH][1] if CONFIG_PATH in snapshot else ""
            value = json.loads(held) if held.strip() else {}
            merged = {**value, "specs": apply(dict(value.get("specs") or {}))}
            return ({CONFIG_PATH: json.dumps(merged, indent=2, ensure_ascii=False) + "\n"}, None)
        self._store(change, "configure", sync=False)

    # -- the one write path ---------------------------------------------------- #
    def _store(self, apply, message, sync: bool = True, drop: tuple = (),
               collapse: bool = False) -> dict[str, str]:
        """The one write path: `sync=False` moves only the local pending ref, `sync=True`
        sends the store to the remote. Every `apply` records the activity events of what it
        changes in the same commit (`_recording`)."""
        if apply is not None:
            apply = self._recording(apply)
        heads = getattr(self, "_tip_memo", None)
        if not (sync and self._memo_own):       # a sync starts from the heads our own write left
            self._tip_memo = None
        try:
            if not sync:
                self._written = None
                self._heads_hint = heads if heads and time.monotonic() - heads[0] <= TIP_MEMO_S else None
                blobs = self._store_local(apply, message)
                if self._written is not None:
                    # The local write moved only the pending ref, by a compare-and-swap it just won:
                    # the next read inside the memo window needs no `for-each-ref`.
                    self._tip_memo = (time.monotonic(), *self._written)
                    self._written = None
                    self._keep_memo = True
                    self._memo_own = True
                return blobs
            return self._store_sync(apply, message, drop, collapse)
        finally:
            if self._keep_memo:
                self._keep_memo = False
            else:
                self._tip_memo = None
                self._memo_own = False

    # -- the activity feed ------------------------------------------------------ #
    def _recording(self, apply):
        """`apply` plus the events of the spec documents it changes, appended to this writer's
        file of the day. The time and the ids are fixed once per call, outside `apply`, so a
        compare-and-swap retry re-applies the same events over the new view."""
        moment = activity.now_utc()
        at = activity.stamp(moment)
        prefix = moment.strftime("%Y%m%dT%H%M%S%fZ")

        def recorded(snapshot):
            changes, extra = apply(snapshot)
            if not changes:
                return changes, extra
            events = self._events_for(snapshot, changes, at, prefix)
            if not events:
                return changes, extra
            path = activity.event_path(at, self._writer())
            held = changes.get(path)
            if held is None:
                held = snapshot[path][1] if path in snapshot else ""
            if held and not held.endswith("\n"):
                held += "\n"
            return {**changes, path: held + activity.render_lines(events)}, extra
        return recorded

    def _events_for(self, snapshot: "_Tree", changes: dict, at: str, prefix: str) -> list[dict]:
        ids = sorted({sid for p in changes if (sid := _spec_id(p)) is not None})
        if not ids:
            return []
        index = self._index(snapshot)
        override = activity.current_override()
        events: list[dict] = []
        for spec_id in ids:
            before_phase, before_path = index.get(spec_id, (None, None))
            before = snapshot[before_path][1] if before_path else None
            after_phase = after = None
            for phase in ("plans", "archive"):          # an open copy wins, as in `_index`
                path = self._path(phase, spec_id)
                value = changes[path] if path in changes else \
                    (snapshot.blobs.get(path) and _Blob(snapshot.blobs[path]))
                if value:
                    after_phase = phase
                    after = self._texts([value])[value] if isinstance(value, _Blob) else value
                    break
            for kind, fields, scope in activity.diff_events(before, after, before_phase,
                                                             after_phase):
                events.append(activity.make_event(
                    event_id=f"{prefix}-{self._writer()}-{len(events):02d}", at=at, kind=kind,
                    spec=spec_id, actor=self._event_actor(), fields=fields, scope=scope,
                    override=override))
        return events

    def _writer(self) -> str:
        """This clone's writer token: the host and the object directory, hashed."""
        if self._writer_id is None:
            import socket                   # only a write needs it; kept off the import budget
            self._writer_id = activity.writer_token(
                f"{socket.gethostname()}\0{self._objects_dir()}")
        return self._writer_id

    def _event_actor(self) -> dict:
        """`match_actor` over the directory (the branch's `specs.people`, else the repository
        file's) with the identity `_guard_identity` already read — once per instance and
        `QUENCHING_ACTOR` value. Only the person id and `via` reach an event."""
        from quenching.specs.directory import ACTOR_ENV, match_actor, read_directory
        override = os.environ.get(ACTOR_ENV)
        if self._actor_memo is not None and self._actor_memo[0] == override:
            return self._actor_memo[1]
        specs = None
        text = self._config_text()
        try:
            loaded = json.loads(text) if text else None
            specs = loaded.get("specs") if isinstance(loaded, dict) else None
        except ValueError:
            specs = None
        if not (isinstance(specs, dict) and "people" in specs):
            from quenching.common.config import repository_document
            obj, _info, _err = repository_document(self.repo_root)
            specs = obj.get("specs") if isinstance(obj, dict) else None
        people_raw = specs.get("people") if isinstance(specs, dict) else None
        people = read_directory({"people": people_raw or []})[0]
        if "GIT_AUTHOR_IDENT" not in self._idents:
            code, out, _ = self._git("var", "GIT_AUTHOR_IDENT")
            self._idents["GIT_AUTHOR_IDENT"] = (code, out.decode("utf-8", "replace"))
        code, ident = self._idents["GIT_AUTHOR_IDENT"]
        name = ident.partition("<")[0].strip() if code == 0 else ""
        email = identity.ident_email(ident) if code == 0 else ""
        found = match_actor(people, override=override, name=name or None, email=email or None)
        self._actor_memo = (override, found)
        return found

    def _merged_events(self, base: str | None, mine: str, theirs: str | None) -> "_Blob | None":
        """The event file a replay carries: the local blob while the remote did not touch the
        file, else the remote file plus the local lines it lacks. None when the result is the
        remote's own file."""
        if theirs == base:
            return _Blob(mine)
        texts = self._texts([b for b in (base, mine, theirs) if b])
        merged = activity.union_lines(texts.get(base, "") if base else "", texts[mine],
                                      texts.get(theirs, "") if theirs else "")
        if merged == (texts.get(theirs, "") if theirs else ""):
            return None
        if merged == texts[mine]:
            return _Blob(mine)
        self._algo(mine)
        blob = self._put("blob", merged.encode("utf-8"))
        self._blob_text[blob] = merged
        return _Blob(blob)

    def _merged_config(self, base: str | None, mine: str, theirs: str | None) -> "_Blob | None":
        """The `quenching.json` a replay carries: the local blob while the remote did not touch
        it, else the remote file with what the local write changed laid over it, key by key and,
        in `specs.milestones`, id by id. None when the result is the remote's own file."""
        if theirs == base:
            return _Blob(mine)
        if theirs == mine:
            return None
        texts = self._texts([b for b in (base, mine, theirs) if b])
        was, held, now = (json.loads(texts[b]) if b else {} for b in (base, mine, theirs))

        def merge(old, new, other):
            if new == old:
                return other
            if isinstance(new, dict) and isinstance(other, dict):
                old = old if isinstance(old, dict) else {}
                out = {k: merge(old.get(k), new.get(k), other.get(k)) for k in {**other, **new}}
                return {k: v for k, v in out.items() if v is not None}
            if all(isinstance(v, list) and all(isinstance(e, dict) and "id" in e for e in v)
                   for v in (new, other)):
                by_id = [{e["id"]: e for e in (v if isinstance(v, list) else [])}
                         for v in (old, new, other)]
                out = [merge(by_id[0].get(i), by_id[1].get(i), by_id[2].get(i))
                       for i in {**by_id[2], **by_id[1]}]
                return [e for e in out if e is not None]
            return new

        text = json.dumps(merge(was, held, now), indent=2, ensure_ascii=False) + "\n"
        self._algo(mine)
        blob = self._put("blob", text.encode("utf-8"))
        self._blob_text[blob] = text
        return _Blob(blob)

    def _blob_id(self, value: str, sample: str | None) -> str:
        """The id git gives `value` (a text, or a `_Blob` already in the store), unwritten."""
        if isinstance(value, _Blob):
            return str(value)
        data = value.encode("utf-8")
        return hashlib.new(self._algo(sample), f"blob {len(data)}".encode() + b"\0" + data
                           ).hexdigest()

    def _prune_events(self, changes: dict, base: dict[str, str], drop: tuple = ()) -> dict:
        """`changes` against `base` (path -> blob) with the event lines this commit adds kept
        only for the specs whose document it really changes: a write put back to its base text,
        or a spec `drop` discards, leaves no event behind, so the store's "nothing to send"
        still holds."""
        paths = [p for p in changes if activity.is_event_path(p) and changes[p] is not None]
        if not paths:
            return changes
        sample = next(iter(base.values()), None)
        net = {sid for p, v in changes.items() if (sid := _spec_id(p)) is not None
               and (None if v is None else self._blob_id(v, sample)) != base.get(p)}
        net -= {int(d) for d in drop}
        out = dict(changes)
        for path in paths:
            value = out[path]
            text = self._texts([value])[value] if isinstance(value, _Blob) else value
            rows = activity.parse_lines(text)[0]
            if all(row.get("spec") in net for row in rows):
                continue
            held = base.get(path)
            base_text = self._texts([held])[held] if held else ""
            kept = activity.keep_lines(base_text, text, net)
            if kept == base_text:
                out.pop(path)
            elif kept != text:
                out[path] = kept
        return out

    def list_events(self, since: str | None = None,
                    until: str | None = None) -> tuple[list[dict], int]:
        """`(events, skipped)` of the days `since..until` (`YYYY-MM-DD`, inclusive, None open),
        read from the remote tip with the pending writes laid over it, ordered by `(at, id)`.
        Only the blobs of the asked days are loaded, in one batch."""
        snapshot = self._view()
        paths = sorted(p for p in snapshot
                       if (day := activity.path_day(p)) is not None
                       and (since is None or day >= since) and (until is None or day <= until))
        texts = self._texts([snapshot.blobs[p] for p in paths])
        events: list[dict] = []
        skipped = 0
        for path in paths:
            rows, bad = activity.parse_lines(texts[snapshot.blobs[path]])
            events.extend(rows)
            skipped += bad
        events.sort(key=lambda e: (e["at"], e["id"]))
        return events, skipped

    def _store_local(self, apply, message) -> dict[str, str]:
        """Apply `apply(view) -> (changes, _)` and replace the pending commit by a local
        compare-and-swap; nothing reaches the remote, and nothing is fetched either: the write
        builds on the tracking ref as the last fetch left it.

        The pending commit's parent is the remote tip it is based on: a write after a fetch
        persists the replay onto the new tip, unless a spec conflicts — then the pending commit
        keeps its base, so the sync can still name the conflict, and a write to a spec the
        remote changed meanwhile refuses. A write that brings every local change back to its base
        text keeps an EMPTY pending commit instead of deleting the ref: only a sync deletes it, so
        a sync in flight can still tell this write from another sync that retired its commit.
        `pending_state` reports an empty commit as nothing pending, the next sync retires it
        without pushing, and the next write starts its operations and date afresh."""
        if self.read_only:
            raise _refusal("sp-git-read-only", f"the store mirror at {self.mirror_dir} is "
                           "read-only; nothing was written")
        self._guard_identity()
        for attempt in range(MAX_ATTEMPTS):
            if attempt:
                time.sleep(random.uniform(0, 0.01 * 2 ** attempt))
            hint, self._heads_hint = getattr(self, "_heads_hint", None), None
            if hint is not None and not attempt:
                # The heads a read just resolved inside the memo window: the compare-and-swap
                # below is what guards the pending ref, so a first attempt needs no new read.
                tip, pending = hint[1], hint[2]
            else:
                self._seen_pending = None
                tip = self._local_tip()
                # The same `for-each-ref` read the pending ref; the compare-and-swap still guards it.
                pending = self._seen_pending[0] if self._seen_pending else self._pending()
            replay = self._replay(pending, tip) if pending else \
                {"view": self._snapshot(tip).blobs, "changes": {}, "conflicts": [], "remote": set()}
            changes, _ = apply(_Tree(self, replay["view"]))
            if not changes:
                return {}
            if replay["conflicts"]:
                stale = sorted(({_path_owner(p) for p in changes} & replay["remote"])
                               - {c["id"] for c in replay["conflicts"]} - {None})
                if stale:
                    raise blocked_write_refusal(stale, replay["conflicts"])
                base, parent = pending, self._parent(pending)
            else:
                base, parent = tip, tip
                changes = self._prune_events({**replay["changes"], **changes},
                                             self._snapshot(tip).blobs)
                if not changes and pending is None:
                    return {}
            subject = message() if callable(message) else message
            # An empty pending commit holds no unsent write: its operations and date are over.
            live = pending if pending and not self._empty(pending) else None
            ops = self._ops(live)
            ops += [subject] if subject not in ops else []
            # The author date stays the first unsent write's, so `status` can say since when.
            since = self._show("reading the pending date", "%aI", live).decode().strip() \
                if live else None
            commit, blobs = self._commit(base, changes, f"{COMMIT_PREFIX} {'; '.join(ops)}",
                                         [parent] if parent else [], author_date=since)
            landed = pending
            if pending is None and self._empty(commit):
                code = 0                    # a write that changes nothing leaves no pending ref
            else:
                landed = commit
                # Back to the base text, the commit is kept empty rather than deleted: a sync in
                # flight that sent `pending` must still see this write and carry it (`_close`).
                code = self._git("update-ref", "-m", "quenching: pending write",
                                 self.pending_ref, commit, pending or "")[0]
            if code == 0:
                self._written = (tip, landed)       # the heads this very write left behind
                return blobs
        raise _refusal("sp-git-cas-exhausted",
                       f"the pending ref '{self.pending_ref}' kept moving — {MAX_ATTEMPTS} local "
                       "writes lost the compare-and-swap; nothing was written",
                       attempts=MAX_ATTEMPTS)

    def _tree(self, commit: str) -> str:
        """A commit's tree, memoized: a commit never changes, so it is asked once."""
        if commit not in self._trees:
            self._trees[commit] = self._git_ok("reading a store tree", "rev-parse", "--verify",
                                               f"{commit}^{{tree}}").decode().strip()
        return self._trees[commit]

    def _empty(self, commit: str) -> bool:
        """Whether a pending commit holds no change against its base."""
        parent = self._parent(commit)
        return parent is not None and self._tree(commit) == self._tree(parent)

    def _sync_replay(self, tip: str | None, fetched: bool,
                     drop: tuple = ()) -> tuple[str | None, str | None, dict]:
        """`(tip, pending, replay)` for a sync. A conflict seen on a tip this sync did not fetch
        (a cached tracking ref may be stale) is judged again on a fresh fetch, once, before the
        caller refuses on it."""
        for n in range(2):
            memo = getattr(self, "_tip_memo", None)
            if n == 0 and memo is not None and memo[1] == tip \
                    and time.monotonic() - memo[0] <= TIP_MEMO_S:
                pending = memo[2]           # read with the tip, by the same `for-each-ref`
            else:
                pending = self._pending()
            replay = self._replay(pending, tip, drop) if pending else \
                {"view": self._snapshot(tip).blobs, "changes": {}, "conflicts": []}
            if not replay["conflicts"] or fetched:
                break
            tip, fetched = self._fetch(), True
        return tip, pending, replay

    def _sync_tip(self) -> tuple[str | None, bool]:
        """The tip a sync starts from, and whether reading it fetched."""
        if not self._memo_own:
            self._tip_memo = None
        before = self._fetched_at
        tip = self._tip()
        return tip, self._fetched_at != before

    def _guard_pending_conflicts(self) -> None:
        """Refuse NOW what the sync would refuse: a pending spec that conflicts with the remote.
        A creation calls it before its card exists, so a refusal leaves nothing behind."""
        if self.read_only or self._pending() is None:
            return
        _, _, replay = self._sync_replay(*self._sync_tip())
        if replay["conflicts"]:
            refusal = conflict_refusal(replay["conflicts"])
            refusal.err["message"] += " — checked before the card was created, so no card and " \
                                      "no spec were created"
            raise refusal

    def _store_sync(self, apply, message, drop: tuple = (),
                    collapse: bool = False) -> dict[str, str]:
        """Send the store: replay the pending commit onto the remote tip T, run `apply` (the
        sync operation, or None for a bare push) on that view, and push ONE parentless commit
        with `--force-with-lease=<branch>:<T>`, so the branch always holds a single commit.

        Every attempt re-reads the pending ref; a stale lease fetches and retries up to
        `MAX_ATTEMPTS`; a remote that refuses the rewrite receives the same tree as a
        fast-forward child of T (`history: appended`), unless that tree is T's own. A sync that
        would leave the remote tree as it is pushes nothing, except a collapse `collapse` asks
        for. A spec changed on both sides refuses with both blobs and keeps the pending ref.
        Returns `path -> blob` for every text `apply` wrote; `self.last_sync` describes the
        push, with `cardFailures` when a card could not follow it."""
        if self.read_only:
            raise _refusal("sp-git-read-only", f"the store mirror at {self.mirror_dir} is "
                           "read-only; nothing was written")
        self._guard_identity()
        self.last_sync = None
        tip, fetched = self._sync_tip()
        for attempt in range(MAX_ATTEMPTS):
            if attempt:
                # Full jitter, doubling: writers that collided once must not collide again.
                time.sleep(random.uniform(0, 0.1 * 2 ** attempt))
                tip, fetched = self._fetch(), True
            tip, pending, replay = self._sync_replay(tip, fetched, drop)
            if replay["conflicts"]:
                raise conflict_refusal(replay["conflicts"])
            changes = apply(_Tree(self, replay["view"]))[0] if apply else {}
            changes = self._prune_events({**replay["changes"], **changes},
                                         self._snapshot(tip).blobs, drop)
            collapsible = bool(collapse and tip and self._parent(tip))
            if not changes and not collapsible:
                self._close(pending, tip, tip)
                return {}
            subject = message() if callable(message) else message
            ops = self._ops(pending) + [f"drop {spec_id}" for spec_id in drop]
            ops += [subject] if subject and subject not in ops else []
            text = f"{COMMIT_PREFIX} {'; '.join(ops) or 'push'}"
            commit, blobs = self._commit(tip, changes, text, [])
            tree = self._tree(commit)
            same = tip is not None and tree == self._tree(tip)
            if same and not collapsible:
                self._close(pending, tip, tip)
                return blobs
            lease = f"--force-with-lease=refs/heads/{self.branch}:{tip or ''}"
            code, said = self._push(lease, commit)
            history = "collapsed"
            if code != 0 and "[remote rejected]" in said:
                # No right to rewrite (no force push, a protected branch): append the same tree,
                # or nothing at all when the rewrite was only a collapse of T's own tree.
                if same:
                    self._close(pending, tip, tip)
                    self.last_sync = {"commit": None, "previous": tip, "history": "unchanged",
                                      "collapseRefused": True, "attempts": attempt + 1}
                    return blobs
                commit = self._git_ok("creating the commit", "commit-tree", tree,
                                      *(["-p", tip] if tip else []), "-m", text).decode().strip()
                code, said = self._push(None, commit)
                history = "appended"
            if code == 0:
                self._close(pending, commit, tip)
                self.last_sync = {"commit": commit, "previous": tip, "history": history,
                                  "attempts": attempt + 1}
                failures = self._sync_cards(tip, commit)
                if failures:
                    self.last_sync["cardFailures"] = failures
                return blobs
            if "[remote rejected]" in said or \
                    not any(marker in said for marker in _REJECTED_MARKERS):
                code_name = "sp-git-push-transport-retried" if _RETRIED_LINE in said \
                    else "sp-git-push-failed"
                raise _refusal(code_name,
                               f"pushing branch '{self.branch}' to '{self.remote}' failed: "
                               f"{said.strip() or code}; nothing was written",
                               remote=self.remote)
        raise _refusal("sp-git-cas-exhausted",
                       f"branch '{self.branch}' kept moving — {MAX_ATTEMPTS} attempts were "
                       "rejected; nothing was written", attempts=MAX_ATTEMPTS)

    def _push(self, lease: str | None, commit: str) -> tuple[int, str]:
        argv = ["push", "--quiet", "--porcelain", "--no-verify",
                *([lease] if lease else []), self.remote, f"{commit}:refs/heads/{self.branch}"]
        code, out, err = self._git(*argv)
        said = out.decode("utf-8", "replace") + err
        if code != 0 and any(marker in said for marker in _TRANSPORT_MARKERS):
            # A large repository drops the single RPC post: retry once with a bigger buffer over
            # HTTP/1.1, so no agent has to invent the configuration.
            code, out, err = self._git(*_TRANSPORT_CONFIG, *argv)
            said = out.decode("utf-8", "replace") + err
            if code != 0:
                said = f"{said.rstrip()}\n{_RETRIED_LINE}"
        return code, without_credentials(said)

    def _close(self, sent: str | None, pushed: str | None, observed: str | None) -> None:
        """Move the tracking ref from `observed` (the tip the sync read) to `pushed`, and retire
        the pending commit that was `sent`, both by compare-and-swap.

        A tracking ref another process already moved past `observed` stays where it is. A write
        that replaced the pending commit during the sync is carried onto `pushed` instead of
        being dropped — only that write's own changes (`_late`), never the remote's drift
        between the two bases."""
        if pushed and pushed != observed:
            code, _, _ = self._git("update-ref", "-m", "quenching: sync", self.tracking_ref,
                                   pushed, observed or "")
            if code == 0:
                self._fetched_at = time.monotonic()
                self._touch_cache()
        if sent is None:
            return
        for _ in range(MAX_ATTEMPTS):
            code, _, _ = self._git("update-ref", "-d", self.pending_ref, sent)
            if code == 0:
                return
            current = self._pending()
            if current is None:
                # Only a sync deletes the pending ref (a local write keeps it, empty if need be),
                # so another sync already retired what this one sent.
                return
            late, held = self._late(sent, current, pushed)
            if not late:
                code, _, _ = self._git("update-ref", "-d", self.pending_ref, current)
            else:
                parent = pushed
                if held:
                    # The pushed commit moved a spec under the late write: the parent keeps the
                    # document that write was based on, so the next sync judges the conflict.
                    parent, _ = self._commit(pushed, held, f"{COMMIT_PREFIX} late base",
                                             [pushed] if pushed else [])
                ops = [op for op in self._ops(current) if op not in self._ops(sent)]
                commit, _ = self._commit(pushed, late,
                                         f"{COMMIT_PREFIX} {'; '.join(ops) or 'write'}",
                                         [parent] if parent else [])
                code, _, _ = self._git("update-ref", "-m", "quenching: pending write",
                                       self.pending_ref, commit, current)
            if code == 0:
                return

    def _late(self, sent: str, current: str, pushed: str | None) -> tuple[dict, dict]:
        """What a write that landed during the sync adds on top of the pushed commit.

        `current` replaced `sent` while the sync ran, possibly re-based on a newer tracking tip.
        Its intent is every spec that differs from what was sent and that it changed against its
        OWN parent — or that the sync carried, even when the write put it back to its base text:
        the remote cannot move a sent spec under `current` without a conflict, and a conflict
        keeps `current` on its old base, so such a difference is always the late write's.
        Anything else in `sent → current` is the remote's drift between the bases, which the
        pushed commit already holds newer. Returns `(changes onto pushed, held)`: `held` is the
        base document of each late spec the pushed commit changed under it."""
        sent_base, sent_tree = (self._snapshot(self._parent(sent)).blobs,
                                self._snapshot(sent).blobs)
        base, local = self._snapshot(self._parent(current)).blobs, self._snapshot(current).blobs
        pushed_tree = self._snapshot(pushed).blobs
        sent_changed = {p for p in set(sent_base) | set(sent_tree)
                        if sent_base.get(p) != sent_tree.get(p)}
        sent_ids = {_path_owner(p) for p in sent_changed} - {None}
        late_ids = {_path_owner(p) for p in set(base) | set(local) | set(sent_tree)
                    if local.get(p) != sent_tree.get(p)
                    and (base.get(p) != local.get(p) or p in sent_changed)} - {None}
        changes: dict[str, str | None] = {}
        held: dict[str, str | None] = {}
        for spec_id in sorted(late_ids):
            paths = _owned_paths(spec_id, base, local, sent_tree, pushed_tree)
            mine = {p: _Blob(local[p]) if p in local else None
                    for p in paths if local.get(p) != pushed_tree.get(p)}
            if not mine:
                continue                    # the pushed commit already holds what it wrote
            # What the late write read: the sent document when the sync carried this spec,
            # otherwise its own base.
            read = sent_tree if spec_id in sent_ids else base
            if any(read.get(p) != pushed_tree.get(p) for p in paths):
                held.update({p: _Blob(read[p]) if p in read else None for p in paths})
            changes.update(mine)
        # Standalone artifacts carry no document to conflict with, so they are rescued on
        # their own: a write that landed while the sync ran is re-based onto the pushed commit.
        for path in sorted(set(base) | set(local) | set(sent_tree)):
            if not (path.startswith(ARTIFACTS_DIR + "/") or activity.is_event_path(path)
                    or path == CONFIG_PATH) \
                    or _path_owner(path) is not None:
                continue
            if local.get(path) != sent_tree.get(path) and \
                    (base.get(path) != local.get(path) or path in sent_changed):
                changes[path] = _Blob(local[path]) if path in local else None
        return changes, held

    def _sync_cards(self, before: str | None, after: str) -> list[dict]:
        """One card request per spec whose lifecycle facts changed between the two tips; a
        spec the sync created already has its card. Returns the card failures.

        The card client is first resolved here, after the push landed: a provider that cannot
        be resolved (no Azure defaults or project, no GitHub repository) is each transition's
        card failure, never the sync's.

        A COMPOSITE FOLLOWS ITS MEMBERS. The snapshot holds every document at `after`, so the
        member states are derived without a store read; a composite whose member changed is
        forced into the transition set even when its own lifecycle key did not move."""
        from quenching.specs.parse.epics import (derive_composition, is_remote,
                                                 parse_items)
        unresolved = None
        try:
            if self.card() is None:
                return []
        except BackendRefusal as exc:
            unresolved = exc.err
        old, new = self._snapshot(before), self._snapshot(after)
        changed = {_spec_id(p) for p in set(old.blobs) | set(new.blobs)
                   if old.blobs.get(p) != new.blobs.get(p)} - {None}
        old_index, new_index = self._index(old), self._index(new)

        infos: dict[tuple[str, str], dict] = {}

        def at(tip: str, path: str, phase: str, text: str) -> dict:
            key = (tip, path)
            if key not in infos:
                infos[key] = derive_info(self._descriptor(_spec_id(path), phase, path), text)
            return infos[key]

        pairs = []
        for spec_id in sorted(changed):
            if spec_id not in old_index or spec_id not in new_index:
                continue
            (old_phase, old_path), (new_phase, new_path) = old_index[spec_id], new_index[spec_id]
            pairs.append((at("old", old_path, old_phase, old[old_path][1]),
                          at("new", new_path, new_phase, new[new_path][1])))
        by_id = {}
        for sid, (phase, path) in new_index.items():
            by_id[str(sid)] = at("new", path, phase, new[path][1])
        member_states: dict[str, list[dict]] = {}
        parents: set[str] = set()
        for sid, info in by_id.items():
            items = parse_items(info)
            if not items:
                continue
            ids = [str(i["spec"]) for i in items if i["spec"]]
            members = {k: by_id.get(k) for k in ids}
            unreadable = {k for k in ids if is_remote(k) or k not in by_id}
            derived = derive_composition(info, members, unreadable=unreadable)
            member_states[sid] = [{"id": i["spec"], "label": i["label"],
                                   "title": i["title"], "status": i["status"]}
                                  for i in derived["items"]]
            if any(k in changed for k in ids):
                parents.add(sid)
        force = parents - {str(new["id"]) for _, new in pairs}
        return self._card_transitions(pairs, unresolved, member_states, force)

    def push(self, drop: tuple = (), collapse: bool = True) -> dict:
        """Send every pending write of the clone; `drop` discards those specs' local writes
        first. `collapse` also rewrites a branch that holds more than one commit when nothing
        is pending (`cq specs push`); the code-side sync points pass False."""
        self._store(None, "", drop=tuple(int(d) for d in drop), collapse=collapse)
        return self.last_sync or {"commit": None, "history": "unchanged"}

    def pending_state(self) -> dict | None:
        """The unsent local writes, without reading the remote: `{specs, artifacts, since,
        commit}`; None when nothing is pending, an empty pending commit included.

        AN ARTIFACT-ONLY PENDING IS STILL A PENDING. The artifact capability writes below
        `specs/artifacts/`, and a handoff with no spec of its own is exactly that case: report
        it here, or `push` says "nothing pending" and the next sync retires the ref with the
        handoff inside."""
        pending = self._pending()
        if pending is None:
            return None
        base = self._parent(pending)
        before, local = self._snapshot(base).blobs, self._snapshot(pending).blobs
        touched = {p for p in set(before) | set(local) if before.get(p) != local.get(p)}
        specs = sorted({_path_owner(p) for p in touched} - {None})
        standalone = sorted(p[len(ARTIFACTS_DIR) + 1:] for p in touched
                            if p.startswith(ARTIFACTS_DIR + "/") and _path_owner(p) is None)
        if not specs and not standalone and CONFIG_PATH not in touched:
            return None
        oldest = self._show("reading the pending date", "%aI", pending).decode().strip()
        # git 2.45+ prints UTC as `Z` and older releases as `+00:00`: one form for every caller.
        oldest = datetime.fromisoformat(oldest).isoformat()
        return {"specs": specs, "artifacts": standalone, "since": oldest, "commit": pending}

    def _guard_identity(self) -> None:
        """The author and committer emails `commit-tree` will sign with, judged like the text
        and against the declared allowlist: `_store` pushes with `--no-verify`, so no hook ever
        sees them."""
        try:
            allow = identity.load_allowlist(self.repo_root)
        except identity.AllowlistInvalid as invalid:
            raise BackendRefusal({"code": "sp-identity-allowlist-invalid", "exit": 2,
                                  "key": identity.KEY,
                                  "message": f"{invalid}; nothing was written"}) from None
        for var in ("GIT_AUTHOR_IDENT", "GIT_COMMITTER_IDENT"):
            # Read once per backend instance; the judgement below still runs on every write.
            if var not in self._idents:
                code, out, _ = self._git("var", var)
                self._idents[var] = (code, out.decode("utf-8", "replace"))
            code, text = self._idents[var]
            email = identity.ident_email(text)
            findings = scan_text(f"git var {var}", email, patterns(require_denylist=False)) \
                if code == 0 else []
            if findings:
                raise BackendRefusal(store_refusal(findings))
            if code == 0 and allow and not identity.allowed(email, allow):
                raise BackendRefusal({
                    "code": "sp-identity-not-allowed", "exit": 2, "where": f"git var {var}",
                    "email": email,
                    "message": f"{email} ({var}) is outside {identity.KEY}; "
                               f"{identity.STAGED_REMEDY} — nothing was written"})

    def _objects_dir(self) -> str:
        """The object directory this repository writes to, asked of git once per instance."""
        if self._objdir is None:
            self._objdir = real_git_path(self.repo_root, self._git_ok(
                "locating the object directory", "rev-parse",
                "--git-path", "objects").decode("utf-8", "replace").strip())
        return self._objdir

    def _algo(self, sample: str | None) -> str:
        """The repository's object hash: read off a sha it already holds, else asked once."""
        if self._hash_name is None:
            if sample:
                self._hash_name = "sha256" if len(sample) == 64 else "sha1"
            else:
                fmt = self._git_ok("reading the object format", "rev-parse",
                                   "--show-object-format").decode().strip()
                self._hash_name = "sha256" if fmt == "sha256" else "sha1"
        return self._hash_name

    def _put(self, kind: str, data: bytes) -> str:
        """Write one loose object the way git does — `<kind> <size>\\0<data>`, deflated, under
        `objects/<2>/<rest>`, written aside and renamed — and return its id. An object already
        loose is left alone, so the call is idempotent."""
        payload = f"{kind} {len(data)}".encode() + b"\0" + data
        sha = hashlib.new(self._hash_name or "sha1", payload).hexdigest()
        folder = os.path.join(self._objects_dir(), sha[:2])
        target = os.path.join(folder, sha[2:])
        if not os.path.exists(target):
            os.makedirs(folder, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=folder, prefix="tmp_obj_")
            try:
                with os.fdopen(fd, "wb") as handle:
                    handle.write(zlib.compress(payload))
                os.chmod(tmp, 0o444)
                os.replace(tmp, target)
            except BaseException:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
                raise
        return sha

    def _full(self, commit: str) -> dict[str, tuple[str, str]]:
        """Every non-tree entry of a commit's tree, `path -> (mode, id)`, from one `ls-tree`;
        a commit this instance built already knows its own."""
        if commit not in self._listings:
            out = self._git_ok("listing the store tree", "ls-tree", "-r", "-z", "--full-tree", commit)
            listing: dict[str, tuple[str, str]] = {}
            for record in out.split(b"\0"):
                if record:
                    meta, path = record.split(b"\t", 1)
                    mode, _, sha = meta.split(b" ")
                    listing[path.decode("utf-8")] = (mode.decode(), sha.decode())
            self._listings[commit] = listing
        return self._listings[commit]

    def _write_trees(self, listing: dict[str, tuple[str, str]]) -> str:
        """The tree objects of a flat `path -> (mode, id)` listing, written bottom-up; the root's id."""
        root: dict = {}
        for path, entry in listing.items():
            node = root
            *folders, name = path.split("/")
            for folder in folders:
                node = node.setdefault(folder, {})
            node[name] = entry

        def write(node: dict) -> str:
            rows = []
            for name, value in node.items():
                if isinstance(value, dict):
                    rows.append((name.encode("utf-8") + b"/", b"40000 " + name.encode("utf-8"),
                                 write(value)))
                else:
                    rows.append((name.encode("utf-8"), value[0].encode() + b" " + name.encode("utf-8"),
                                 value[1]))
            rows.sort(key=lambda row: row[0])        # git orders a folder as `name/`
            return self._put("tree", b"".join(head + b"\0" + bytes.fromhex(sha)
                                              for _, head, sha in rows))
        return write(root)

    def _commit(self, base: str | None, changes: dict[str, str | None], message: str,
                parents: list[str], author_date: str | None = None) -> tuple[str, dict[str, str]]:
        """Build one commit with `base`'s tree plus `changes`, on `parents`: no checkout, no
        worktree, no index. The new blobs and trees are written as loose objects from here and
        only `commit-tree` signs it. A `_Blob` change is staged by sha; `blobs` reports only the
        texts hashed here."""
        listing = dict(self._full(base)) if base else {}
        self._algo(next((sha for _, sha in listing.values()), base))
        blobs: dict[str, str] = {}
        for path, value in changes.items():
            if value is None:
                listing.pop(path, None)
            elif isinstance(value, _Blob):
                listing[path] = ("100644", str(value))
            else:
                blobs[path] = self._put("blob", value.encode("utf-8"))
                listing[path] = ("100644", blobs[path])
        tree = self._write_trees(listing)
        commit = self._git_ok("creating the commit", "commit-tree", tree,
                              *[arg for p in parents for arg in ("-p", p)], "-m", message,
                              env={**os.environ, "GIT_AUTHOR_DATE": author_date}
                              if author_date else None).decode().strip()
        self._trees[commit] = tree      # a commit never changes: its tree and parent are known
        self._parents[commit] = parents[0] if parents else None
        self._shown[(commit, "%B")] = message.encode("utf-8") + b"\n"
        self._listings[commit] = listing
        # The new tree is the base's plus `changes`: its `specs/` listing and the texts hashed
        # here are known, so the next read of this commit spawns no `ls-tree` nor `cat-file`.
        self._snapshots[commit] = {path: entry[1] for path, entry in listing.items()
                                   if (path.startswith(SPECS_DIR + "/") or path == CONFIG_PATH)
                                   and entry[0] != "160000"}
        for path, sha in blobs.items():
            self._blob_text[sha] = changes[path]
        return commit, blobs


class _Tree:
    """`path -> (blob, text)` at one tip. Texts load lazily, or in one batch on `preload`, so
    a write re-applied on a new tip reads only the documents it touches."""

    def __init__(self, backend: GitBackend, blobs: dict[str, str]) -> None:
        self._backend = backend
        self.blobs = blobs

    def __iter__(self):
        return iter(self.blobs)

    def __contains__(self, path: str) -> bool:
        return path in self.blobs

    def __getitem__(self, path: str) -> tuple[str, str]:
        blob = self.blobs[path]
        return blob, self._backend._texts([blob])[blob]

    def get(self, path: str, default=None):
        return self[path] if path in self.blobs else default

    def preload(self) -> None:
        """Decode every DOCUMENT in one batch; artifacts load only when something reads one.

        `list --lean` derives a title from each spec and nothing from an artifact, so warming
        the whole subtree would read a handoff's bytes for no answer — and an artifact that is
        not UTF-8 (written by hand, outside the API that refuses one) would fail the listing
        that never asked for it."""
        self._backend._texts([blob for path, blob in self.blobs.items()
                              if _spec_id(path) is not None])


_STORES: dict[tuple[str, str], GitBackend] = {}


def origin_url(repo: str) -> str | None:
    """The `origin` URL of `repo`: the one this process already read, else one `remote get-url`.
    A repository that had none is not asked again until its own `.git/config` changes."""
    url = remembered_remote_url(repo, DEFAULT_REMOTE)
    if url is None and os.path.isdir(repo) and not remote_known_absent(repo, DEFAULT_REMOTE):
        run = subprocess.run(["git", "-C", repo, "remote", "get-url", DEFAULT_REMOTE],
                             capture_output=True, text=True, encoding="utf-8", errors="replace",
                             timeout=GIT_TIMEOUT_S, check=False)
        url = run.stdout.strip() if run.returncode == 0 else ""
        remember_remote_url(repo, DEFAULT_REMOTE, url)
        if not url:
            remember_remote_absent(repo, DEFAULT_REMOTE)
    return url or None


def open_git_backend(root: str, mirror_dir: str | None = None) -> tuple[SpecBackend | None, dict]:
    """The `git` store for this repository — one instance per repository and process, so the
    config loader and the commands share the one fetch."""
    repo = find_repo_root(root)
    key = (os.path.abspath(repo), mirror_dir or "")
    if key in _STORES:
        return _STORES[key], {}
    url = origin_url(repo)
    if not url:
        return None, {"code": "sp-git-no-remote", "exit": 2,
                      "message": f"the git store needs a '{DEFAULT_REMOTE}' remote in {repo}; "
                                 "no spec was read or written"}
    backend = GitBackend(repo, mirror_dir=mirror_dir, remote_url=url)
    _STORES[key] = backend
    return backend, {}


def branch_config(root: str) -> dict:
    """The branch's specs-axis configuration for the config loader; {} when unreadable."""
    backend, err = open_git_backend(root)
    if err or backend is None:
        return {}
    try:
        return backend.read_config()                       # type: ignore[union-attr]
    except BackendRefusal:
        return {}
