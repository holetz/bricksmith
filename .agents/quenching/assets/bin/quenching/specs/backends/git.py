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
read-only guards block: a mirror's `read_only`, and `require_store_writes`
(`QUENCHING_SPECS_READ_ONLY`, `SpecBackend.read_only`). A fetch is a read."""
from __future__ import annotations

import functools
import hashlib
import json
import os
import random
import re
import secrets
import subprocess
import sys
import tempfile
import time
import zlib
from datetime import datetime

from quenching.common import identity
from quenching.common import git as common_git
from quenching.common.git import network_command, time_left, unattended_env
from quenching.common.output import flag_value, mcp_call, printable, root_arg, shell_line
from quenching.common.cache import cache_path
from quenching.common.config import find_repo_root
from quenching.common.git import (real_git_path, remember_remote_absent, remember_remote_url,
                                   remembered_remote_url, remote_known_absent)
from quenching.common.leak import (DenylistRefused, declared_denylist, guard_store_name,
                                   guard_store_write, masked_name, name_findings,
                                   normalize_paths, patterns, pending_findings, pending_refusal,
                                   scan_text, store_refusal, unwritten)
from quenching.common.remote import without_credentials
from quenching.specs.backends.base import (BackendRefusal, SpecBackend, artifact_owner,
                                           check_artifact, require_store_writes)
from quenching.specs.backends.lean_cache import LeanCache, lean_key
from quenching.specs import activity, elements
from quenching.specs.parse.epics import presentation_level
from quenching.specs.parse import PHASES, derive_info, derive_labels, resolve_one
from quenching.specs.parse.fields import set_frontmatter_record


STORE_BRANCH = "quenching"
DEFAULT_REMOTE = "origin"
SPECS_DIR = "specs"
PHASE_DIRS = {"plans": "specs", "archive": "specs/archive"}
ARTIFACTS_DIR = "specs/artifacts"
# The append-only logs (`quenching.specs.notes`): notes per day and clone, read marks per clone.
# Every point of the sync unites them by line id, so no side's line is ever dropped.
LOG_DIRS = {kind: f"{ARTIFACTS_DIR}/_{kind}" for kind in ("notes", "reads")}
COUNTER_PATH = "specs/.next-id"
CONFIG_PATH = "quenching.json"
LOCATOR_PREFIX = "quenching:"
COMMIT_PREFIX = "[skip ci] specs:"
FETCH_TTL_S = 30
TIP_MEMO_S = 1.0   # one read pass resolves the tip once; a longer-lived process re-reads it
MAX_ATTEMPTS = 5
RESERVE_ATTEMPTS = 40   # reserving an id: every creator racing for one may win a lap first
CACHE_VERSION = 1
GIT_TIMEOUT_S = 120
#: How long a fetch repeats itself while this `.git` will not take the tracking ref.
LOCK_RETRY_S = 5
#: How long a write that first re-reads the remote waits for it (`fetch_now`).
FRESH_FETCH_S = 10
GIT_NO_ANSWER = 127   # git did not run, or ran past the timeout
#: The one limit on a whole `specs new`, over every network command it runs.
CREATE_DEADLINE_S = 30
_OUT_OF_TIME = "the time limit for creating a spec ran out before the remote answered"
NO_FETCH_ENV = "QUENCHING_SPECS_NO_FETCH"
PENDING_PREFIX = "refs/quenching/pending/"

# A push the remote turned down because someone else moved the branch first — the one failure
# that is retried. Anything else (auth, network, a protected branch) refuses at once.
# A push that fails on a large repository (the remote hangs up or the POST buffer is too small).
_TRANSPORT_MARKERS = ("http.postBuffer", "RPC failed", "hung up unexpectedly", "curl 55", "curl 56",
                      "curl 65", "unable to rewind rpc post data")
_TRANSPORT_CONFIG = ("-c", "http.postBuffer=1048576000", "-c", "http.version=HTTP/1.1")
_WRITES_LINE = "quenching-writes: "
_WRITES = re.compile(rf"\n\n{_WRITES_LINE}(\d+)$")
_RETRIED_LINE = "quenching: retried once with http.postBuffer=1048576000, http.version=HTTP/1.1"

_REJECTED_MARKERS = ("[rejected]", "non-fast-forward", "fetch first", "stale info",
                     "cannot lock ref", "failed to update ref", "is at ")
# The reason on a `[remote rejected]` status line when another writer held or moved the ref. Git 2.50
# updates refs in one batch and names the race by the last two.
_DISPUTED_REASONS = ("cannot lock ref", "failed to update ref", "incorrect old value provided",
                     "reference already exists")
# The porcelain status line of the ref, never what a hook prints (those lines start with `remote:`).
_REMOTE_REJECTED = re.compile(r"^!\t[^\t]*\t\[remote rejected\] \((.*)\)\s*$", re.M)


def _ref_disputed(said: str) -> bool:
    reasons = _REMOTE_REJECTED.findall(said)
    return bool(reasons) and all(r.startswith(_DISPUTED_REASONS) for r in reasons)


def _refusal(code: str, message: str, **extra) -> BackendRefusal:
    return BackendRefusal({"code": code, "exit": 2, "message": message, **extra})


def _specs_namespace(text: str | None) -> dict:
    """The `specs` object of a `quenching.json` text, or {}."""
    try:
        value = json.loads(text) if text is not None else {}
    except ValueError:
        return {}
    specs = value.get("specs") if isinstance(value, dict) else None
    return specs if isinstance(specs, dict) else {}


def stale_write_refusal(spec_id: int, expected: str, actual: str | None) -> BackendRefusal:
    """The document changed on the branch after the caller read it."""
    return _refusal(
        "sp-git-stale-write",
        f"spec {spec_id} changed on branch '{STORE_BRANCH}' after it was read — expected blob "
        f"{expected[:12]}, found {(actual or 'none')[:12]}; re-read the spec and reapply the "
        "change instead of merging two documents automatically",
        id=spec_id, expectedBlob=expected, actualBlob=actual,
        remedy="re-read the spec and reapply the change")


def _discards(spec_id: int, before: dict, local: dict, remote: dict) -> list[dict]:
    """What `--drop` of the spec deletes beside its notes (`_dropped_notes`): each unsent change
    the remote does not hold, with the command that prints its text (the blob outlives the drop
    until git prunes it)."""
    return [{"path": p, "blob": local.get(p),
             "read": shell_line(["git", "cat-file", "-p", local[p]]) if p in local else None}
            for p in sorted(_owned_paths(spec_id, before, local))
            if before.get(p) != local.get(p) != remote.get(p)]


def discard_lines(entries) -> str:
    """One line per `(spec, entry)` of `_discards`."""
    return "".join(f"\n  spec {spec}: {printable(e['path'])} — "
                   + (f"`{e['read']}`" if e["read"] else "a removal, no text to save")
                   + (f" (notes {', '.join(printable(n) for n in e['notes'])})"
                      if e.get("notes") else "")
                   for spec, e in entries)


def _listed(conflicts: list[dict]) -> str:
    return discard_lines((c["id"], e) for c in conflicts for e in c["discards"])


def conflict_refusal(conflicts: list[dict]) -> BackendRefusal:
    """The same spec changed locally and on the remote since the pending writes were based."""
    named = "; ".join(f"spec {c['id']}: local blob {(c['localBlob'] or 'none')[:12]}, remote blob "
                      f"{(c['remoteBlob'] or 'none')[:12]}" for c in conflicts)
    return _refusal(
        "sp-git-stale-write",
        f"unsent local writes conflict with branch '{STORE_BRANCH}' — {named}; "
        "`cq specs push --drop <id>` deletes every unsent write of that spec, the notes on it "
        "included. Save each text first, then drop and reapply on the remote document:"
        f"{_listed(conflicts)}",
        conflicts=conflicts, ids=[c["id"] for c in conflicts],
        remedy="save the listed texts, then `cq specs push --drop <id>`")


def blocked_write_refusal(ids: list[int], conflicts: list[dict]) -> BackendRefusal:
    """A local write to specs the remote changed, while the pending writes cannot move onto the
    new tip because OTHER specs conflict: the written specs are named, the blockers beside them."""
    blocking = [c["id"] for c in conflicts]
    return _refusal(
        "sp-git-stale-write",
        f"spec(s) {', '.join(map(str, ids))} changed on branch '{STORE_BRANCH}' since the unsent "
        "local writes were based, and those writes cannot move onto the new tip while spec(s) "
        f"{', '.join(map(str, blocking))} conflict — nothing was written; resolve that conflict "
        "first: save each text below, run `cq specs push --drop <id>` (it deletes them all), then "
        f"reapply this change:{_listed(conflicts)}",
        ids=ids, blockedBy=blocking, conflicts=conflicts,
        remedy="resolve the conflicting specs with `cq specs push --drop <id>`, then reapply")


def _is_log(path: str) -> bool:
    return path.startswith(tuple(d + "/" for d in LOG_DIRS.values()))


def _is_named(path: str) -> bool:
    """Whether a person chose the last segment of `path`: an artifact's name or an element's id.
    Every other path of the store is made of numbers, dates and the writer's token."""
    return path.startswith(ARTIFACTS_DIR + "/") and not _is_log(path)


def _line_id(line: str) -> str | None:
    """The `id` of a log line, or None for a line that carries none: such a line is kept as is."""
    try:
        row = json.loads(line)
    except (ValueError, RecursionError):
        return None
    return row["id"] if isinstance(row, dict) and isinstance(row.get("id"), str) else None


def _line_spec(line: str) -> int | None:
    """The spec a log or event line is about: a note's target, an event's own `spec`."""
    try:
        row = json.loads(line)
    except (ValueError, RecursionError):
        return None
    if not isinstance(row, dict):
        return None
    target = row.get("target")
    if isinstance(target, dict):
        found = target.get("id") if target.get("kind") == "spec" else None
    else:
        found = row.get("spec")
    found = str(found)
    return int(found) if found.isascii() and found.isdigit() else None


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

# Every derived field of a lean row: derived, demanded of a cached row and read from this one table,
# so a new field is recomputed instead of missing from a row another version cached.
_LEAN_FIELDS = {
    "title": lambda info: info["frontmatter"].get("title", ""),
    "records": derive_labels,
    "epic": lambda info: info["frontmatter"].get("epic"),
    "workItemType": lambda info: info["frontmatter"].get("workItemType"),
    "level": presentation_level,
}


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
        self._refused_at: float | None = None   # wall clock of the last fetch that failed
        self._saw_branch = False                # this process's last fetch or push left a ref
        self._absent_at: float | None = None    # its last fetch answered "no store", and when
        self._snapshots: dict[str, dict[str, str]] = {}
        self._blob_text: dict[str, str] = {}
        self._derived: dict[int, tuple[tuple[str, str], dict]] = {}   # spec id -> ((blob, path), info)
        self._kept: dict[str, tuple] = {}       # name -> (key, what was made from it), `kept`
        self._indexed: tuple[dict, dict] | None = None      # (blobs of a snapshot, its `_index`)
        self._replayed: tuple[tuple[str, str | None], dict[str, str]] | None = None   # what `_view` last laid over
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
        self._element_conflicts: list[dict] = []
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

    def _git(self, *argv: str, stdin: bytes | None = None, env: dict | None = None,
             timeout: int | None = None) -> tuple[int, bytes, str]:
        limit, network = timeout or GIT_TIMEOUT_S, network_command(argv)
        left = time_left() if network else None
        if left is not None:
            if left <= 0:
                return GIT_NO_ANSWER, b"", _OUT_OF_TIME
            limit = min(limit, left)
        run_git = common_git.run_network if network else functools.partial(subprocess.run, capture_output=True)
        try:
            run = run_git([*self._base(), *argv], input=stdin, timeout=limit,
                          env=unattended_env(self._base(), argv, env))
        except subprocess.TimeoutExpired as exc:
            if not network:
                return GIT_NO_ANSWER, b"", self._shown_error(str(exc))
            if left is not None and limit == left:
                return GIT_NO_ANSWER, b"", _OUT_OF_TIME
            # A mirror names its source by URL, which tells which remote never answered.
            source = "".join(f" from {arg}" for arg in argv if "://" in arg)
            return GIT_NO_ANSWER, b"", self._shown_error(
                f"the remote did not answer within {limit:g}s{source}")
        except (OSError, subprocess.SubprocessError) as exc:
            # A timeout names the whole command, and a mirror's fetch names its source by URL.
            return GIT_NO_ANSWER, b"", self._shown_error(str(exc))
        return run.returncode, run.stdout, self._shown_error(run.stderr.decode("utf-8", "replace"))

    def _shown_error(self, text: str) -> str:
        """git's own words as a message may carry them: no credential and no whole local path."""
        return normalize_paths(without_credentials(text), self.repo_root)

    def _recovery(self) -> str:
        """What brings back an object of the branch this clone lost; `--refetch` is git 2.36."""
        if self.mirror_dir:
            return (f"remove the store mirror at {normalize_paths(self.mirror_dir, self.repo_root)}, "
                    "then run the command again")
        found = re.search(r"(\d+)\.(\d+)", self._git("version")[1].decode("utf-8", "replace"))
        if found and (int(found[1]), int(found[2])) < (2, 36):
            start = "this git has no `git fetch --refetch` (2.36 or newer): "
            again = "clone the repository again and run the command in the new clone"
            if self._git("rev-parse", "--verify", "--quiet", self.pending_ref)[0] == 1:
                return start + again            # nothing is held here
            return (f"{start}run `cq specs push` in this clone, then {again}; if that push fails "
                    "(rejected, offline, or the tree is missing), keep this clone: the unsent "
                    f"write is held in `{self.pending_ref}`")
        fetch = shell_line(["git", "fetch", "--refetch", self.remote, self.branch])
        return f"run `{fetch}` in this clone, then the command again"

    def _lost(self, code: str, what: str, **extra) -> BackendRefusal:
        remedy = self._recovery()
        return _refusal(code, f"{what}; {remedy}", remedy=remedy, **extra)

    def _git_ok(self, action: str, *argv: str, stdin: bytes | None = None,
                env: dict | None = None) -> bytes:
        code, out, err = self._git(*argv, stdin=stdin, env=env)
        if code != 0:
            raise _refusal("sp-git-failed", f"git failed while {action}: {err.strip() or code}",
                           action=action)
        return out

    def _ref_lock(self, ref: str) -> tuple[str, dict]:
        """`(sentence, fields)` naming the `.lock` file that stands beside `ref`, or `("", {})`.
        It is never removed here: a live git may hold it, and nothing says who left it."""
        code, out, _ = self._git("rev-parse", "--git-path", f"{ref}.lock")
        if code != 0:
            return "", {}
        lock = os.path.abspath(os.path.join(self.repo_root,
                                            out.decode("utf-8", "replace").strip()))
        try:
            age = max(0, int(time.time() - os.path.getmtime(lock)))
        except OSError:
            return "", {}
        remove = shell_line(["del" if os.name == "nt" else "rm", lock])
        said = (f"a lock file stands at {lock}, {age}s old; remove it only when no git process "
                f"runs in this repository: {remove}")
        return said, {"lock": lock, "ageSeconds": age, "remove": remove}

    def write_blocker(self) -> str | None:
        """Also a pending ref this user cannot write: the local write is a ref update."""
        why = super().write_blocker()
        if why:
            return why
        code, out, _ = self._git("rev-parse", "--git-path", self.pending_ref)
        if code != 0:
            return None
        folder = os.path.dirname(os.path.join(self.repo_root, out.decode("utf-8", "replace").strip()))
        while not os.path.isdir(folder):
            folder = os.path.dirname(folder)
        if not os.access(folder, os.W_OK | os.X_OK):
            return f"the specs store is not writable: {folder}"
        return None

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
                               f"remote '{self.remote}' has no URL in "
                               f"{normalize_paths(self.repo_root)}")
        if not os.path.isdir(self.mirror_dir):
            os.makedirs(os.path.dirname(self.mirror_dir) or ".", exist_ok=True)
            subprocess.run(["git", "init", "--quiet", "--bare", self.mirror_dir],
                           capture_output=True, timeout=GIT_TIMEOUT_S, check=False)
        return self.remote_url

    def _fetch(self, resolve: bool = True, timeout: int | None = None) -> str | None:
        """One fetch of the store branch into the tracking ref; the tip, or None when the
        remote has no store branch yet. `resolve=False` skips reading the tip back, for a
        caller that resolves it together with the pending ref."""
        source = self._fetch_source()
        argv = ("fetch", "--quiet", "--no-tags", "--no-write-fetch-head",
                source, f"+refs/heads/{self.branch}:{self.tracking_ref}")
        code, _, err = self._git(*argv, **({"timeout": timeout} if timeout else {}))
        absent, answered, lost, since = False, False, 0, 0.0
        while code not in (0, GIT_NO_ANSWER):
            # Only the exit code of `ls-remote --exit-code` is read, never git's sentence, which it
            # translates: 2 is a remote that answered without the branch.
            probe = self._git("ls-remote", "--exit-code", "--heads", source,
                              f"refs/heads/{self.branch}",
                              **({"timeout": timeout} if timeout else {}))[0]
            absent, answered = probe == 2, probe == 0
            if probe != 0:
                break
            # The remote answers and has the branch, so the fetch failed on this side: another
            # writer of this `.git` holds or just moved the tracking ref. It is repeated until
            # `LOCK_RETRY_S` of such losses: what still fails then (a stale `.lock` file, a
            # read-only `.git`) is not contention, and surfaces below with git's reason.
            since = since or time.monotonic()
            if lost and (time.monotonic() - since >= LOCK_RETRY_S or time_left() == 0):
                break
            lost += 1
            time.sleep(random.uniform(0, min(0.02 * 2 ** lost, 0.5)))
            code, _, err = self._git(*argv, **({"timeout": timeout} if timeout else {}))
        self._fetched_at = time.monotonic()
        self._saw_branch = code == 0
        self._absent_at = self._fetched_at if absent else None
        if code != 0:
            if absent:
                self._git("update-ref", "-d", self.tracking_ref)
                self._touch_cache()
                self.read_refusal = None
                return None
            self._refused_at = time.time()
            # Only a failure on this side can be a lock's: the remote answered and has the branch.
            said, held = self._ref_lock(self.tracking_ref) if answered else ("", {})
            raise _refusal("sp-git-fetch-failed",
                           f"could not fetch branch '{self.branch}' from '{self.remote}': "
                           f"{err.strip() or code}" + (f" — {said}" if said else ""),
                           remote=self.remote, **held)
        self._touch_cache()
        self.read_refusal = None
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
            code, out, err = self._git("rev-parse", "--verify", "--quiet",
                                       f"{self.tracking_ref}^{{commit}}")
            # 1 is `--quiet` saying there is no such ref; anything else is no answer at all.
            self.tip_unread = None if code in (0, 1) else (
                f"git did not say what '{self.tracking_ref}' holds ({err.strip() or code})")
            return (out.decode().strip() or None) if code == 0 else None
        self.tip_unread = None
        if not self.read_only:
            self._seen_pending, self.pending_unread = (found.get(self.pending_ref),), None
        return found.get(self.tracking_ref)

    def has_local_ref(self) -> bool:
        return self._local_tip() is not None or self._pending_for_read() is not None

    def _pending(self) -> str | None:
        """The clone's pending commit, or None; a read-only mirror never has one. Refuses when git
        does not answer: read as None, a push would report `unchanged` and send nothing."""
        if self.read_only:
            return None
        code, out, err = self._git("rev-parse", "--verify", "--quiet",
                                   f"{self.pending_ref}^{{commit}}")
        if code not in (0, 1):                  # 1 is `--quiet` saying the ref does not exist
            raise _refusal("sp-git-pending-unread",
                           f"git did not say whether '{self.pending_ref}' holds unsent writes "
                           f"({err.strip() or code}); any that it holds stay local to this clone "
                           "— run `cq specs push` to send them")
        return (out.decode().strip() or None) if code == 0 else None

    never_reached = False                # a repository started here whose remote never answered
    pending_unread: str | None = None    # why the last read could not tell what is pending
    tip_unread: str | None = None        # the same for the tracking tip
    _config_warned = False

    def _pending_for_read(self) -> str | None:
        """`_pending` for a read: one that git leaves unanswered goes on from the pushed tip and
        says so. A push, a sync and a write ask `_pending`, which refuses."""
        self.pending_unread = None
        try:
            return self._pending()
        except BackendRefusal as refused:
            self.pending_unread = refused.err["message"]
            print(f"warning: {self.pending_unread}", file=sys.stderr)
            return None

    def _remote_sign(self) -> str | None:
        """What says something may have come from a remote, or None for a repository started here
        that holds nothing from one: an unborn HEAD with no refs, or a HEAD whose history begins
        with `commit (initial)`. Whatever git does not answer is a sign too."""
        code, out, _ = self._git("rev-parse", "--git-common-dir")
        common = real_git_path(self.repo_root, out.decode("utf-8", "replace").strip())
        if code != 0 or not os.path.isdir(common):
            return "git did not locate the repository"
        code, out, _ = self._git("for-each-ref", "--format=%(refname)")
        if code != 0:
            return "git did not list the refs"
        refs = out.decode("utf-8", "replace").split()
        tracked = next((ref for ref in refs if ref.startswith("refs/remotes/")), None)
        if tracked:
            return f"a remote-tracking ref exists ({tracked})"
        if os.path.exists(os.path.join(common, "shallow")):
            return "the repository is shallow"
        worktrees = os.path.join(common, "worktrees")
        linked = os.listdir(worktrees) if os.path.isdir(worktrees) else []
        for folder in (common, *(os.path.join(worktrees, name) for name in linked)):
            try:
                # A fetch that failed leaves the file empty: nothing came with it.
                if os.path.getsize(os.path.join(folder, "FETCH_HEAD")):
                    return "a non-empty FETCH_HEAD exists"
            except FileNotFoundError:
                pass
            except OSError:
                return "FETCH_HEAD could not be read"
        # A clone of an empty repository tracks a branch of it; a bare or mirror clone is bare.
        code, out, _ = self._git("config", "--local", "--get-regexp",
                                 r"^(branch\..*\.remote|remote\..*\.mirror|core\.bare)$")
        if code not in (0, 1):
            return "git did not read the configuration"
        set_by_clone = [line for line in out.decode("utf-8", "replace").splitlines()
                        if line != "core.bare false"]
        if set_by_clone:
            return f"the git configuration sets `{'`, `'.join(set_by_clone)}`"
        code, _, _ = self._git("rev-parse", "--verify", "--quiet", "main-worktree/HEAD")
        if code == 1:                   # unborn
            other = next((ref for ref in refs if not ref.startswith(PENDING_PREFIX)), None)
            return f"refs exist while HEAD is unborn ({other})" if other else None
        if code != 0:
            return "git did not answer for HEAD"
        code, out, _ = self._git("log", "-g", "--no-show-signature", "--format=%gs",
                                 "main-worktree/HEAD")
        history = out.decode("utf-8", "replace").splitlines()
        if code != 0 or not history:
            return "HEAD has a commit and no reflog"
        if not history[-1].startswith("commit (initial)"):
            return "the HEAD history does not begin with `commit (initial)`"
        return None

    def _answered_absent(self) -> bool:
        """Whether a fetch of this process still stands for "there is no store": within the TTL,
        or, where reads never fetch (the portal), until its background fetch says otherwise."""
        return self._absent_at is not None and (
            not self.fetch_on_read or time.monotonic() - self._absent_at <= FETCH_TTL_S)

    def _held_ref(self) -> tuple[str | None, str]:
        """`(ref, sha)` of the tracking ref, else the pending one; `(None, "")` with neither."""
        for ref in (self.tracking_ref, self.pending_ref):
            code, out, err = self._git("rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}")
            if code == 0:
                return ref, out.decode().strip()
            if code != 1:
                raise _refusal("sp-git-failed", f"git did not answer for '{ref}': "
                               f"{err.strip() or code}")
        return None, ""

    def held_config(self) -> dict:
        """The `specs` namespace of the pushed tip (of the pending commit where nothing was ever
        pushed), from the local refs. Refuses when git does not answer, or when there is no local
        ref, the remote was not read either (refused, or fetching is off) and something may have
        come from it. A repository
        started here goes on and `read_notice` says the policy was not read.

        "No policy" comes from a local ref that was read or from a fetch of this process that
        answered there is no store: with neither and no refusal standing, it fetches here."""
        self._lift_refusal()
        ref, sha = self._held_ref()
        absent = self._answered_absent()
        may_ask = os.environ.get(NO_FETCH_ENV, "") in ("", "0")
        if ref is None and not self.read_refusal and not absent and may_ask:
            try:
                self._fetch(resolve=False)
            except BackendRefusal as refused:
                self.read_refusal = refused.err
            self._tip_memo = None
            ref, sha = self._held_ref()
            absent = self._absent_at is not None
        # Read once: another thread may lift the refusal while this one decides.
        refusal = self.read_refusal
        # Fetching is off and no ref is here: the remote was not asked, so nothing is known.
        unasked = ref is None and not may_ask and not absent
        # No pushed tip and no answer from the remote: what it declares is unknown.
        unread = (bool(refusal) or unasked) and ref != self.tracking_ref
        sign = self._remote_sign() if unread else None
        self.never_reached = unread and sign is None
        if ref is None:
            if refusal and not self.never_reached:
                raise _refusal("sp-git-failed", f"this clone holds no copy of branch "
                               f"'{self.branch}', so whether the repository has a store, and what "
                               f"it allows, is unknown; restore access to remote '{self.remote}' "
                               f"and run it again. It is not taken for a repository started here: "
                               f"{sign}. Tried: {refusal['message']}")
            if unasked and not self.never_reached:
                raise _refusal("sp-git-failed", f"this clone holds no copy of branch "
                               f"'{self.branch}' and fetching is off, so whether the repository "
                               f"has a store, and what it allows, is unknown; unset "
                               f"{NO_FETCH_ENV} and run it again, with remote '{self.remote}' "
                               f"reachable. It is not taken for a repository started here: {sign}")
            # A refusal another thread lifted leaves no answer: only these say "no policy".
            if not (self.never_reached or absent):
                raise _refusal("sp-git-failed", f"this clone holds no copy of branch "
                               f"'{self.branch}' and no fetch from remote '{self.remote}' has "
                               "answered that there is no store; run it again")
            return {}
        blob = self._snapshot(sha).blobs.get(CONFIG_PATH)
        return _specs_namespace(self._texts([blob])[blob] if blob else None)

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
        body = _WRITES.sub("", body)
        return [op.strip() for op in body.split(";") if op.strip()]

    def pending_writes(self, commit: str | None) -> int:
        """How many local writes a pending commit accumulated; 1 for one that does not say."""
        if commit is None:
            return 0
        body = self._show("reading the pending message", "%B", commit).decode("utf-8", "replace").strip()
        found = _WRITES.search(body)
        return int(found[1]) if found else 1

    def _cache_stamp(self) -> float | None:
        """When a process of this clone last fetched or pushed with success, or None."""
        try:
            with open(self._cache_file, encoding="utf-8") as handle:
                value = json.load(handle)
        except (OSError, ValueError):
            return None
        if not isinstance(value, dict) or value.get("version") != CACHE_VERSION:
            return None
        stamp = value.get("fetchedAt")
        return stamp if isinstance(stamp, (int, float)) else None

    def _cache_fresh(self) -> bool:
        stamp = self._cache_stamp()
        return stamp is not None and time.time() - stamp <= FETCH_TTL_S

    def _lift_refusal(self, pushed: bool = False) -> None:
        """Drop a fetch refusal once the remote answered after it: a push of this process
        (`pushed`), or a fetch or push of any process, which the shared cache records. Reading
        the local refs proves nothing, and neither does an older cache entry."""
        if not self.read_refusal or self.read_refusal.get("code") != "sp-git-fetch-failed":
            return
        if not pushed:
            stamp = self._cache_stamp()
            if stamp is None or self._refused_at is None or stamp <= self._refused_at:
                return
        self.read_refusal = None

    def _touch_cache(self) -> None:
        try:
            os.makedirs(os.path.dirname(self._cache_file), exist_ok=True)
            with open(self._cache_file, "w", encoding="utf-8") as handle:
                json.dump({"version": CACHE_VERSION, "fetchedAt": time.time()}, handle)
        except OSError:
            pass

    # A long-lived reader (the portal) sets this False and fetches when a person asks, so no
    # read ever waits on the network.
    fetch_on_read = True
    # True while such a reader answers a read: `read_specs` then derives only the documents whose
    # blob changed since it last did. A blob is immutable, so nothing here is ever invalidated.
    keep_derived = False
    # True while such a reader answers one page: every read of it sees the tip the first one saw.
    hold_heads = False
    provisional: str | None = None      # why the last capture's id was not published
    read_refusal: dict | None = None    # set by the config loader's readers, see `refused_read`
    # What the elements read could not give. A fetch that answers says nothing about it, so it is
    # kept apart and only a new read of the elements clears it.
    element_refusals: dict = {}      # kind -> refusal; replaced, never mutated

    @property
    def element_refusal(self) -> dict | None:
        """What `read_elements` still could not give, over every kind, or None."""
        said = [self.element_refusals[kind] for kind in sorted(self.element_refusals)]
        if not said:
            return None
        return {**said[0], "message": "; ".join(str(r.get("message")) for r in said)}

    def _element_read(self, kind: str, refusal: dict | None) -> None:
        others = {k: v for k, v in self.element_refusals.items() if k != kind}
        self.element_refusals = {**others, kind: refusal} if refusal else others

    def index_signature(self) -> tuple:
        """`(tip, pending, refusal code)` as they stand, read without the network: it changes
        exactly when a read would answer differently."""
        self._tip_memo = None
        self._lift_refusal()
        return (*self._heads(), (self.read_refusal or self.element_refusal or {}).get("code"))

    def fetch_now(self) -> None:
        """One fetch a write waits on before judging what it expects, bounded by
        `FRESH_FETCH_S`; a remote that does not answer refuses, so nothing is written."""
        self._fetch(resolve=False, timeout=FRESH_FETCH_S)
        self._tip_memo = None          # the next read sees what was fetched

    def fetched_view(self) -> dict:
        """One fetch whatever the caches say, then what a read sees with it: `{"view": path ->
        blob, "conflicts": [...], "elements": [...]}`, the last being the element values the
        unsent writes replace. A remote that does not answer refuses; a repository whose branch
        was never pushed answers with its unsent writes."""
        self._fetch(resolve=False)
        self._tip_memo = None
        tip, pending = self._local_tip(), self._pending()
        if self.tip_unread:
            raise _refusal("sp-git-failed", self.tip_unread)
        if pending is None:
            return {"view": dict(self._snapshot(tip).blobs), "conflicts": [], "elements": []}
        replay = self._replay(pending, tip)
        return {key: replay[key] for key in ("view", "conflicts", "elements")}

    def refresh_remote(self) -> None:
        """One fetch of the store branch, for a background caller; a refusal is kept for
        `read_notice`."""
        try:
            self._fetch(resolve=False)
            if self.element_refusal:            # the person may have brought the object back
                self._tip_memo = None
                for kind in elements.KINDS:
                    self.read_elements(kind)
        except BackendRefusal as refused:
            self.read_refusal = refused.err

    def read_notice(self) -> dict | None:
        """What to tell a reader while the last store read stands refused, or a ref of the store
        went unread; None otherwise."""
        self._lift_refusal()
        err = self.read_refusal or self.element_refusal
        if not err:
            unread = self.tip_unread or self.pending_unread
            if not unread:
                return None
            return {"code": "sp-store-read-refused", "refusal": "sp-git-ref-unread",
                    "message": "a ref of the store could not be read, so specs may be missing "
                               "from this answer or out of date: "
                               + normalize_paths(unread, self.repo_root)}
        said = ("the role policy could not be read and remote "
                f"'{self.remote}' was never reached from this repository, so nothing was checked "
                "against it: " if self.never_reached else
                "the store read was refused, so what the store branch holds "
                "(configuration, milestones, objectives) may be missing or out of date: ")
        return {"code": "sp-store-read-refused", "refusal": err.get("code"),
                "message": said + normalize_paths(str(err.get("message")), self.repo_root),
                **({"remedy": err["remedy"]} if err.get("remedy") else {})}

    def _fetched_fresh(self) -> bool:
        return self._fetched_at is not None and time.monotonic() - self._fetched_at <= FETCH_TTL_S

    def _tip(self) -> str | None:
        """The tip a read sees: no fetch while this process fetched or wrote within the TTL or
        the cache is fresh, unless there is no local ref to answer from (`_heads`), and none at
        all under `QUENCHING_SPECS_NO_FETCH` (the local ref as it stands). The tip is memoized for `TIP_MEMO_S` only, so one read pass resolves it once and
        a long-lived process (the portal) still sees a commit made outside it; any write clears
        the memo so the next read sees the new tip."""
        return self._heads()[0]

    def _heads(self) -> tuple[str | None, str | None]:
        """`(tip, pending)` under the same memo window as `_tip`."""
        memo = getattr(self, "_tip_memo", None)
        if memo is not None and (self.hold_heads or time.monotonic() - memo[0] <= TIP_MEMO_S):
            return memo[1], memo[2]
        may_fetch = self.fetch_on_read and os.environ.get(NO_FETCH_ENV, "") in ("", "0")
        own = self._fetched_fresh()
        cached = may_fetch and not own and self._cache_fresh()
        if may_fetch and not own and not cached:
            self._fetch(resolve=False)
        tip, pending = self._local_heads()
        # With no local ref, a freshness this clone's refs do not bear out is not trusted: the
        # directory may have been cloned again, and an empty store has no role policy.
        if may_fetch and tip is None and pending is None and (cached or own and self._saw_branch):
            self._fetch(resolve=False)
            tip, pending = self._local_heads()
        # An unanswered read is never memoized: a write inside the window would trust the None.
        self._tip_memo = None if self.pending_unread or self.tip_unread \
            else (time.monotonic(), tip, pending)
        self._memo_own = False
        return tip, pending

    def _local_heads(self) -> tuple[str | None, str | None]:
        self._seen_pending, self.pending_unread = None, None
        tip = self._local_tip()
        return tip, self._seen_pending[0] if self._seen_pending else self._pending_for_read()

    # -- the read model -------------------------------------------------------- #
    def _snapshot(self, tip: str | None) -> "_Tree":
        """Everything under `specs/`, and `quenching.json`, at `tip`: one `ls-tree`, texts loaded
        on demand."""
        if tip is None:
            return _Tree(self, {})
        if tip not in self._snapshots:
            code, listing, err = self._git("ls-tree", "-r", "-z", "--full-tree", tip, "--",
                                           SPECS_DIR, CONFIG_PATH)
            if code != 0:
                what = f"git failed while listing the store tree: {err.strip() or code}"
                if code == GIT_NO_ANSWER:
                    raise _refusal("sp-git-failed", what, action="listing the store tree")
                raise self._lost("sp-git-failed", what, action="listing the store tree")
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
        held = self._replayed
        if held is None or held[0] != (pending, tip):       # two commits decide it, and neither changes
            held = self._replayed = ((pending, tip), self._replay(pending, tip)["view"])
        return _Tree(self, held[1])

    def _replay(self, pending: str, tip: str | None, drop: tuple = ()) -> dict:
        """The pending commit replayed onto `tip`, judged per spec ID.

        Returns `view` (the `specs/` listing a read sees), `changes` (path -> `_Blob` or None,
        relative to `tip`), `conflicts` (specs changed on both sides to different results; the
        view keeps the local document) and `remote` (spec IDs the remote changed since the
        pending base). `specs/.next-id` takes the larger value; `drop` discards those specs'
        local writes, their unsent notes included."""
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
                                                      if p in remote), None),
                                  "discards": self._all_discards(spec_id, before, local,
                                                                 remote)})
            for path in sorted(paths):
                if local.get(path) != remote.get(path):
                    changes[path] = _Blob(local[path]) if path in local else None
        # A standalone artifact belongs to no spec and cannot conflict; it still has to reach
        # the view, or a write of one is invisible until the next sync and then lost.
        for path in sorted(touched):
            if path.startswith(ARTIFACTS_DIR + "/") and _path_owner(path) is None \
                    and not _is_log(path):
                changes[path] = _Blob(local[path]) if path in local else None
        for path in sorted(p for p in touched if _is_log(p) and p in local):
            merged = self._merged_log(local[path], remote.get(path), drop)
            if merged is not None:
                changes[path] = merged
        # The activity feed is append-only and partitioned per writer: the local file wins as is
        # while the remote left it alone, and is merged by event id when it did not.
        for path in sorted(p for p in touched if activity.is_event_path(p) and p in local):
            merged = self._merged_events(before.get(path), local[path], remote.get(path))
            if merged is not None:
                changes[path] = merged
        # An element both sides wrote is merged field by field instead of taken whole.
        element_conflicts: list[dict] = []
        for path in sorted(p for p in touched if elements.is_element_path(p)):
            merged, found = self._merged_element(path, before.get(path), local.get(path),
                                                 remote.get(path))
            element_conflicts += found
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
        return {"view": view, "changes": changes, "conflicts": conflicts, "remote": remote_ids,
                "elements": element_conflicts}

    def _log_texts(self, blobs: list[str]) -> dict[str, str]:
        """`blob -> text` of log files. A hand edit may leave bytes that are not UTF-8: they
        come as surrogates and are written back as they were. Never cached with the documents,
        which decode strictly."""
        return self._texts(blobs, "surrogateescape", {})

    def _put_log(self, text: str, sample: str | None) -> "_Blob":
        self._algo(sample)
        return _Blob(self._put("blob", text.encode("utf-8", "surrogateescape")))

    def _texts(self, blobs: list[str], errors: str = "strict",
               cache: dict | None = None) -> dict[str, str]:
        """`blob -> text` through one `cat-file --batch` for whatever is not cached yet.
        Blobs are immutable, so the cache never needs invalidating."""
        cache = self._blob_text if cache is None else cache
        missing = list(dict.fromkeys(b for b in blobs if b not in cache))
        if missing:
            out = self._git_ok("reading the store blobs", "cat-file", "--batch",
                               stdin="".join(f"{blob}\n" for blob in missing).encode())
            pos = 0
            for blob in missing:
                newline = out.index(b"\n", pos)
                header = out[pos:newline].split(b" ")
                if len(header) != 3:            # `<oid> missing`: one line, no content
                    raise self._lost("sp-git-object-missing", f"object {blob} of branch "
                                     f"'{self.branch}' is not in this clone")
                size = int(header[2])
                cache[blob] = out[newline + 1:newline + 1 + size].decode("utf-8", errors)
                pos = newline + 1 + size + 1
        return {blob: cache[blob] for blob in blobs}

    @staticmethod
    def _path(phase: str, spec_id: int) -> str:
        return f"{PHASE_DIRS[phase]}/{spec_id}.md"

    def _read_index(self, snapshot: "_Tree") -> dict[int, tuple[str, str]]:
        """`_index` of a snapshot being read, made once while the same one is read again."""
        held = self._indexed
        if held is None or held[0] is not snapshot.blobs:
            held = self._indexed = (snapshot.blobs, self._index(snapshot))
        return held[1]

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
        index = self._read_index(snapshot)
        cache = None
        if lean:
            cache = LeanCache(self._lean_cache_dir())
            # Only blobs the cache has not derived yet are read: a warm listing loads no text.
            cold = [snapshot.blobs[path] for spec_phase, path in index.values()
                    if cache.get(lean_key(spec_phase, snapshot.blobs[path]), _LEAN_FIELDS) is None]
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
                fields = cache.get(key, _LEAN_FIELDS)
                if fields is None:
                    info = self._derive(snapshot, spec_id, spec_phase, path)
                    fields = {name: derive(info) for name, derive in _LEAN_FIELDS.items()}
                    cache.put(key, fields)
                row.update({"title": fields["title"],
                            "state": "closed" if spec_phase == "archive" else "open",
                            **{name: fields[name] for name in _LEAN_FIELDS},
                            "records": list(fields["records"])})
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
        index = self._read_index(snapshot)
        wanted = {str(s): index.get(int(s)) if str(s).isdigit() else None for s in spec_ids}
        snapshot._backend._texts([snapshot.blobs[p[1]] for p in wanted.values() if p])
        out: dict[str, dict | None] = {}
        for key, hit in wanted.items():
            if hit is None:
                out[key] = None
                continue
            out[key] = self._derive(snapshot, int(key), *hit)
        return out

    def _derive(self, snapshot: "_Tree", spec_id: int, phase: str, path: str) -> dict:
        """The `info` of one document of `snapshot`; under `keep_derived` its derivation is reused
        while the blob stands."""
        seen = (snapshot.blobs[path], path)
        held = self._derived.get(spec_id) if self.keep_derived else None
        if held is None or held[0] != seen:
            info = derive_info(self._descriptor(spec_id, phase, path), snapshot[path][1])
            info["_git_blob"] = seen[0]
            if not self.keep_derived:
                return info
            held = self._derived[spec_id] = (seen, info)
        return {**held[1], "frontmatter": dict(held[1]["frontmatter"])}

    def kept(self, name: str, key, make):
        """One value per `name`, only under `keep_derived`: a write and the CLI make their own."""
        if key is None or not self.keep_derived:
            return make()
        held = self._kept.get(name)
        if held is None or held[0] != key:
            held = self._kept[name] = (key, make())
        return held[1]

    def read_archived_marked(self, marker: str) -> list[dict]:
        """One snapshot and one blob load; a document without `marker` is never parsed."""
        snapshot = self._view()
        hits = [(i, path) for i, (phase, path) in self._index(snapshot).items()
                if phase == "archive"]
        snapshot._backend._texts([snapshot.blobs[path] for _, path in hits])
        out = []
        for spec_id, path in hits:
            text = snapshot[path][1]
            if marker in text:
                out.append(self._derive(snapshot, spec_id, "archive", path))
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
                    card: int | None = None, push: bool | str = True) -> str:
        """Store a new spec.

        With a card provider and no explicit ID, the card is created FIRST (one request) and
        its native number becomes the spec's ID. `card=<n>` adopts an existing tracker item
        instead: the document is written under that number, then the item is rewritten to the
        thin card. `spec_id` alone is the hook for an ID the caller already owns; with none of
        them the branch counter allocates one under the same compare-and-swap.

        `push=False` leaves the document in the clone's local pending commit for the sync
        (`cq specs push`, `cq git push`, `cq git pr create`) to send. `push="alone"` is the
        capture path: the document stays pending too, and an id the counter allocates is first
        reserved on the remote, which receives the counter alone; when the remote cannot take
        it, `provisional` says why the id may still collide. The default keeps the
        write-through contract the migration and the tests' fixtures rely on."""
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

    def _reserve(self) -> tuple[int, str | None]:
        """Take the next id on the remote: push `specs/.next-id` and nothing else, under a
        message that carries the number and a nonce (two equal commits would both push). Returns
        `(id, why it is not reserved)`; a push with no answer asks for another number."""
        asked = {"id": 0, "floor": 0}

        def apply(snapshot):
            views = [snapshot]
            if pending := self._pending():      # its ids are taken too, though unsent
                views.append(self._snapshot(pending))
            highest = max((i for view in views for i in self._index(view)), default=0)
            held = [view.get(COUNTER_PATH, ("", ""))[1].strip() for view in views]
            asked["id"] = max([highest + 1, asked["floor"],
                               *(int(text) for text in held if text.isdigit())])
            return {COUNTER_PATH: f"{asked['id'] + 1}\n"}, None

        for _ in range(2):
            try:
                self._store(apply, lambda: f"reserve {asked['id']} {secrets.token_hex(8)}",
                            alone=True)
                return asked["id"], None
            except BackendRefusal as exc:
                why = exc.err.get("message") or exc.err.get("code")
                if not exc.err.get("unanswered") or time_left() == 0:
                    break
                asked["floor"] = asked["id"] + 1
        # The refusal's own words deny a write that did happen: the capture is kept.
        return asked["id"], re.sub(r"\s*(?:;|—) nothing was written", "", str(why))

    def _create(self, phase: str, text: str, spec_id: int | str | None,
                push: bool | str = True) -> str:
        allocated: dict[str, int] = {}
        number, unreserved = 0, None
        # A card's number is already unique, and with no remote there is nobody to collide with.
        if push == "alone" and spec_id is None \
                and not self._git("remote", "get-url", self.remote)[0]:
            number, unreserved = self._reserve()

        def apply(snapshot):
            ids = set(self._index(snapshot))
            highest = max(ids, default=0)
            held = snapshot.get(COUNTER_PATH, ("", ""))[1].strip()
            counter = int(held) if held.isdigit() else highest + 1
            if spec_id is None:
                new_id = number if number and number not in ids else max(counter, highest + 1)
            else:
                new_id = int(spec_id)
                if new_id in ids:
                    raise _refusal("sp-git-id-taken", f"spec {new_id} already exists on branch "
                                   f"'{self.branch}'; nothing was written", id=new_id)
            allocated["id"] = new_id
            return {self._path(phase, new_id): text,
                    COUNTER_PATH: f"{max(counter, new_id + 1)}\n"}, None

        if push is True:
            self._store(apply, lambda: f"create {allocated['id']}")
        else:
            # A local pending write, like `write_specs`. `_store_local` never fetches, so the tip
            # is brought up to date here through the same TTL cache as any read: the id is
            # allocated over the remote's counter, and a clone that raced inside the cache window
            # is refused at the push, never overwritten.
            held, self.fetch_on_read = self.fetch_on_read, self.fetch_on_read and not unreserved
            try:
                if not self.read_only:
                    self._tip()
                self._store(apply, lambda: f"create {allocated['id']}", sync=False)
            finally:
                self.fetch_on_read = held
            if number and number != allocated["id"]:
                unreserved = f"another write of this clone took id {number} first"
            if unreserved:
                self.provisional = unreserved
        return LOCATOR_PREFIX + self._path(phase, allocated["id"])

    def _taken(self, snapshot: "_Tree", items: list[tuple[int, str, str]]) -> list[int]:
        """The ids of `items` under which `snapshot` holds another document or phase."""
        index = self._index(snapshot)
        self._texts([snapshot.blobs[index[i][1]] for i, _, _ in items if i in index])
        return [i for i, phase, text in items if i in index
                and (index[i][1] != self._path(phase, i) or snapshot[index[i][1]][1] != text)]

    def import_conflicts(self, items: list[tuple[int, str, str]]) -> list[int]:
        """The ids `import_specs` would refuse, without writing."""
        return self._taken(self._view(), items)

    def import_specs(self, items: list[tuple[int, str, str]],
                     config: dict | None = None) -> list[str]:
        """Write N documents under THEIR OWN IDs in ONE commit — the migration batch.

        `items` is `[(id, phase, text)]`. A document already on the branch with the same text
        and phase is left alone, so a re-run is a no-op; one that differs refuses the whole
        batch, because a migration must never overwrite what the branch already holds.
        `config`, when given, is the `specs` namespace written to the branch's
        `quenching.json` in the SAME commit; the file's other keys stay. Returns the paths written."""
        items = [(spec_id, phase, guard_store_write(text, self.repo_root, None, BackendRefusal))
                 for spec_id, phase, text in items]

        def apply(snapshot):
            conflicts = self._taken(snapshot, items)
            if conflicts:
                raise _refusal("sp-git-id-taken", "the branch already holds different "
                               f"documents for spec(s) {', '.join(map(str, conflicts))}; "
                               "nothing was written", ids=conflicts)
            index = self._index(snapshot)
            changes: dict[str, str | None] = {self._path(phase, spec_id): text
                                              for spec_id, phase, text in items
                                              if spec_id not in index}
            if config is not None:
                held_text = self._config_text(snapshot)
                rendered = json.dumps({**self._config_document(snapshot), "specs": config},
                                      indent=2, ensure_ascii=False) + "\n"
                if held_text != rendered:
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

    def store_files(self) -> dict[str, str]:
        """`{path: text}` of everything the store holds beside the spec documents, the id
        counter and the configuration: what a migration to a tracker has to account for. Bytes
        that are not UTF-8 come as surrogates."""
        snapshot = self._view()
        paths = sorted(p for p in snapshot if _spec_id(p) is None
                       and p not in (COUNTER_PATH, CONFIG_PATH))
        texts = self._log_texts([snapshot.blobs[p] for p in paths])
        return {path: texts[snapshot.blobs[path]] for path in paths}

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
        path = self._artifact_path(spec_id, name)
        snapshot = self._view()
        if path not in snapshot:        # before the shape: that refusal repeats the name
            guard_store_name(name, self.repo_root, BackendRefusal)
        check_artifact(name, text)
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

    # -- the append-only logs ---------------------------------------------------- #
    def read_log(self, kind: str) -> list[str]:
        """The text of every file of one log (`LOG_DIRS`), pending writes included."""
        snapshot = self._view()
        prefix = LOG_DIRS[kind] + "/"
        blobs = [snapshot.blobs[p] for p in sorted(snapshot) if p.startswith(prefix)]
        texts = self._log_texts(blobs) if blobs else {}
        return [texts[blob] for blob in blobs]

    def append_log(self, kind: str, at: str, rows) -> list[dict]:
        """Append to this clone's file of a log, as one local pending write. `rows(writer)`
        returns the rows; it runs again when the compare-and-swap is lost. Returns them."""
        day = f"{at[:10]}." if kind == "notes" else ""
        path = f"{LOG_DIRS[kind]}/{day}{self._writer()}.jsonl"
        written: list[dict] = []

        def apply(snapshot):
            written[:] = rows(self._writer())
            if not written:
                return {}, None
            blob = snapshot.blobs.get(path)
            held = self._log_texts([blob])[blob] if blob else ""
            held = held if not held or held.endswith("\n") else held + "\n"
            # Only the new lines are judged and normalized: what the file held stays as it is.
            new = guard_store_write(activity.render_lines(written), self.repo_root, None,
                                    BackendRefusal)
            return {path: self._put_log(held + new, blob)}, None

        self._store(apply, f"{kind} append", sync=False)
        return written

    # -- elements -------------------------------------------------------------- #
    def list_elements(self, kind: str) -> tuple[list[dict], list[str]]:
        """`(elements, unreadable ids)` of one kind, by id, read in one batch."""
        snapshot = self._view()
        found = sorted((ident, snapshot.blobs[path]) for path in snapshot
                       if (ident := elements.ident_of(kind, path)))
        texts = self._texts([blob for _, blob in found])
        rows = [(ident, elements.parse(texts[blob], ident)) for ident, blob in found]
        return ([row for _, row in rows if row is not None],
                [ident for ident, row in rows if row is None])

    def update_element(self, kind: str, ident: str, change, sync: bool = True,
                       reads: str | None = None) -> None:
        """Write one element, and the `specs` configuration with it, in ONE commit.

        `change(element, specs)` gets the element (None when there is none) and the `specs`
        namespace of the branch's `quenching.json`, and returns `(element, specs)`: an element
        of None removes the file, a `specs` of None leaves the configuration alone. It runs
        again on a lost push, over the newer view, so it must derive everything from its
        arguments. `sync=False` leaves the write pending, like a spec's. With `reads`, the name
        of a spec artifact, `change` also gets `{spec id: text}` of that artifact, from the same
        view the write lands on."""
        path = elements.element_path(kind, ident)

        def apply(snapshot):
            previous = snapshot[path][1] if path in snapshot else None
            current = elements.parse(previous, ident)
            if previous is not None and current is None:
                raise _refusal("sp-element-unreadable", f"{path} on branch '{self.branch}' is "
                               "no JSON object; nothing was written")
            document = self._config_document(snapshot)
            extra = (self._spec_artifacts(snapshot, reads),) if reads else ()
            element, specs = change(current, dict(document.get("specs") or {}), *extra)
            changes: dict[str, str | None] = {}
            self._element_change(changes, path, ident, previous, current, element)
            self._config_change(changes, document, specs)
            return changes, None

        if sync:
            self._send_at_once(apply, f"element {kind} {ident}", "an element write")
        else:
            self._store(apply, f"element {kind} {ident}", sync=False)

    # -- one artifact across the specs ------------------------------------------ #
    def _spec_artifacts(self, snapshot, name: str) -> dict[int, str]:
        """`{spec id: text}` of the artifact `name` of every spec that has one."""
        found = {owner: snapshot.blobs[path] for path in snapshot
                 if (owner := _path_owner(path)) is not None
                 and path == self._artifact_path(owner, name)}
        texts = self._texts(list(found.values()))
        return {owner: texts[blob] for owner, blob in found.items()}

    def read_spec_artifacts(self, name: str) -> dict[int, str] | None:
        """`_spec_artifacts` over what a read sees, never raising: None when git cannot give it,
        which `read_notice` then says."""
        try:
            rows = self._spec_artifacts(self._view(), name)
        except BackendRefusal as refused:
            if refused.err.get("code") == "sp-git-fetch-failed":
                self.read_refusal = refused.err
            else:
                self._element_read(name, refused.err)
            return None
        self._element_read(name, None)
        return rows

    def update_spec_artifact(self, spec_id: int, name: str, change) -> None:
        """One spec's document and one of its artifacts, in ONE commit sent at once.

        `change(document, artifact, held, specs)` gets the document, the artifact's text (None
        when there is none), the objectives the store holds as elements and the `specs`
        namespace of the branch, and returns `(document, artifact)`, or None to write nothing.
        It runs again on a lost push, over the newer view, so two writers of one artifact keep
        both rows."""
        path = self._artifact_path(spec_id, name)

        def apply(snapshot):
            index = self._index(snapshot)
            if int(spec_id) not in index:
                raise _refusal("sp-unknown-id", f"no spec with id '{spec_id}' on branch "
                               f"'{self.branch}'", id=spec_id)
            doc_path = index[int(spec_id)][1]
            document = snapshot[doc_path][1]
            previous = snapshot[path][1] if path in snapshot else None
            paths = [(ident, p) for p in snapshot
                     if (ident := elements.ident_of("okr", p))]
            held = [elements.parse(snapshot[p][1], ident) for ident, p in paths]
            wrote = change(document, previous, [e for e in held if e is not None],
                           dict(self._config_document(snapshot).get("specs") or {}))
            if wrote is None:
                return {}, None
            text, artifact = wrote
            changes: dict[str, str | None] = {}
            if text != document:
                changes[doc_path] = guard_store_write(text, self.repo_root, document,
                                                      BackendRefusal)
            if artifact != previous:
                check_artifact(name, artifact)
                changes[path] = guard_store_write(artifact, self.repo_root, previous,
                                                  BackendRefusal)
            return changes, None

        self._send_at_once(apply, f"artifact {int(spec_id)} {name}", "a contribution")

    def update_elements(self, kind: str, change, label: str) -> None:
        """Write any number of elements, and the `specs` configuration with them, in ONE commit
        sent at once.

        `change(elements, specs)` gets every element of the kind by id and returns
        `({id: element}, specs)`, read as `update_element` reads them; it runs again on a lost
        push. One element nobody can read refuses the whole write: it can be neither kept in
        place nor moved."""
        def apply(snapshot):
            held = {ident: (path, snapshot[path][1]) for path in snapshot
                    if (ident := elements.ident_of(kind, path))}
            current = {ident: elements.parse(text, ident) for ident, (_, text) in held.items()}
            unread = sorted(ident for ident, element in current.items() if element is None)
            if unread:
                raise _refusal("sp-element-unreadable", f"the element of {kind} "
                               f"`{'`, `'.join(unread)}` on branch '{self.branch}' is no JSON "
                               "object; nothing was written", ids=unread)
            document = self._config_document(snapshot)
            wanted, specs = change(dict(current), dict(document.get("specs") or {}))
            changes: dict[str, str | None] = {}
            for ident, element in wanted.items():
                path, previous = held.get(ident, (elements.element_path(kind, ident), None))
                self._element_change(changes, path, ident, previous, current.get(ident), element)
            self._config_change(changes, document, specs)
            return changes, None

        self._send_at_once(apply, label, "an element write")

    def write_batch(self, documents: dict, projects: dict, label: str, check=None) -> None:
        """Write spec documents and project elements in ONE commit sent at once: all of them or
        none.

        `documents` is `{open spec id: edit(text) -> text}`; `projects` is `{id: change(element,
        specs)}`, read as `update_element` reads it. Both run again on a lost push, over the
        newer view, so nothing read before the call is written back over it. `check(specs,
        milestones)` gets that view's `specs` namespace and the ids of its readable milestone
        elements, and refuses what the documents may no longer point at."""
        def apply(snapshot):
            if check:
                held = {ident: snapshot[path][1] for path in snapshot
                        if (ident := elements.ident_of("milestone", path))}
                check(dict(self._config_document(snapshot).get("specs") or {}),
                      {i for i, text in held.items() if elements.parse(text, i) is not None})
            index = self._index(snapshot)
            changes: dict[str, str | None] = {}
            for spec_id, edit in documents.items():
                if spec_id not in index:
                    raise _refusal("sp-unknown-id", f"no spec with id '{spec_id}' on branch "
                                   f"'{self.branch}'", id=spec_id)
                phase, path = index[spec_id]
                if phase != "plans":
                    raise _refusal("sp-place-closed", f"spec {spec_id} is closed; nothing was "
                                   "written", id=spec_id)
                text = snapshot[path][1]
                new = guard_store_write(edit(text), self.repo_root, text, BackendRefusal)
                if new != text:
                    changes[path] = new
            document = self._config_document(snapshot)
            specs = dict(document.get("specs") or {})
            for ident, change in projects.items():
                path = elements.element_path("project", ident)
                previous = snapshot[path][1] if path in snapshot else None
                current = elements.parse(previous, ident)
                if previous is not None and current is None:
                    raise _refusal("sp-element-unreadable", f"{path} on branch '{self.branch}' "
                                   "is no JSON object; nothing was written")
                element, replaced = change(current, dict(specs))
                self._element_change(changes, path, ident, previous, current, element)
                specs = specs if replaced is None else replaced
            self._config_change(changes, document, specs)
            return changes, None

        self._send_at_once(apply, label, "a batch write")

    @staticmethod
    def _config_document(snapshot) -> dict:
        held = snapshot[CONFIG_PATH][1] if CONFIG_PATH in snapshot else ""
        return json.loads(held) if held.strip() else {}

    @staticmethod
    def _config_change(changes: dict, document: dict, specs: dict | None) -> None:
        if specs is not None and specs != (document.get("specs") or {}):
            changes[CONFIG_PATH] = json.dumps({**document, "specs": specs}, indent=2,
                                              ensure_ascii=False) + "\n"

    def _element_change(self, changes: dict, path: str, ident: str, previous: str | None,
                        current: dict | None, element: dict | None) -> None:
        if element is None and previous is not None:
            changes[path] = None
        elif element is not None and element != current:
            text = guard_store_write(elements.render(element), self.repo_root, previous,
                                     BackendRefusal)
            check_artifact(ident + ".json", text)
            changes[path] = text

    def author(self) -> str | None:
        """Who an element's history names: the directory person, else git's author name."""
        person = self._event_actor().get("actor") or {}
        if person.get("id"):
            return person["id"]
        code, out = self._idents["GIT_AUTHOR_IDENT"]
        name = out.partition("<")[0].strip() if code == 0 else ""
        return name if name and "@" not in name else None

    def read_elements(self, kind: str) -> tuple[list[dict], list[str]]:
        """`list_elements` that never raises: what git cannot give is left out and said by
        `read_notice`, a refused fetch as `read_refusal`, the rest under the kind in
        `element_refusals`, so reading one kind never clears what another could not read."""
        try:
            rows = self.list_elements(kind)
            self._element_read(kind, None)
            return rows
        except BackendRefusal as refused:
            if refused.err.get("code") == "sp-git-fetch-failed":
                self.read_refusal = refused.err     # only a fetch that answers clears it
        # One element git cannot give must not empty the list: read them one by one.
        texts, lost = {}, {}
        try:
            snapshot = self._view()
            for path in snapshot:
                ident = elements.ident_of(kind, path)
                if ident:
                    try:
                        texts[ident] = snapshot[path][1]
                    except BackendRefusal as refused:
                        lost[ident] = refused.err
        except BackendRefusal as refused:
            if refused.err.get("code") == "sp-git-fetch-failed":
                self.read_refusal = refused.err
            else:
                self._element_read(kind, refused.err)
            return [], []
        if lost:
            first = next(iter(lost.values()))
            self._element_read(kind, {
                "code": first.get("code"), "remedy": first.get("remedy"), "ids": sorted(lost),
                "message": f"{kind} {', '.join(f'`{i}`' for i in sorted(lost))} could not be "
                           f"read and is left out: {first.get('message')}"})
        else:
            self._element_read(kind, None)
        rows = [(ident, elements.parse(texts[ident], ident)) for ident in sorted(texts)]
        return ([row for _, row in rows if row is not None],
                [ident for ident, row in rows if row is None])

    # -- configuration on the branch ------------------------------------------ #
    def read_config(self) -> dict:
        """The `specs` namespace of the branch's `quenching.json`, or {} when absent."""
        try:
            return _specs_namespace(self._config_at(*self._heads()))
        except BackendRefusal as refused:
            if not self._config_warned:             # one command asks several times
                self._config_warned = True
                print("warning: the store's quenching.json could not be read, so what it sets is "
                      f"not applied: {refused.err['message']}", file=sys.stderr)
            raise

    def _config_text(self, _snapshot=None) -> str | None:
        """The raw `quenching.json` at the current tracking tip, an unsent local edit laid over
        it, or None."""
        memo = getattr(self, "_tip_memo", None)
        if memo is not None and time.monotonic() - memo[0] <= TIP_MEMO_S:
            tip, pending = memo[1], memo[2]
        else:
            self._seen_pending = None
            tip = self._local_tip()
            pending = self._seen_pending[0] if self._seen_pending else self._pending_for_read()
        return self._config_at(tip, pending)

    def _config_at(self, tip: str | None, pending: str | None) -> str | None:
        if pending:
            mine = self._snapshot(pending).blobs.get(CONFIG_PATH)
            was = self._snapshot(self._parent(pending)).blobs.get(CONFIG_PATH)
            if mine and mine != was:
                theirs = self._snapshot(tip).blobs.get(CONFIG_PATH)
                held = str(self._merged_config(was, mine, theirs) or theirs)
                return self._texts([held])[held]
        blob = self._snapshot(tip).blobs.get(CONFIG_PATH)
        return self._texts([blob])[blob] if blob else None

    def config_document(self) -> dict | None:
        """The whole `quenching.json` of the store, {} when absent, None when it is no JSON
        object with an object `specs`."""
        text = self._config_text()
        try:
            value = json.loads(text) if text and text.strip() else {}
        except ValueError:
            return None
        ok = isinstance(value, dict) and isinstance(value.get("specs", {}), dict)
        return value if ok else None

    def write_config(self, specs_namespace: dict) -> None:
        """Replace the branch's `quenching.json` with `{"specs": specs_namespace}`."""
        text = json.dumps({"specs": specs_namespace}, indent=2, ensure_ascii=False) + "\n"
        self._store(lambda snapshot: ({CONFIG_PATH: text}, None), "configure")

    def update_config(self, apply) -> None:
        """Rewrite the `specs` namespace of the branch's `quenching.json` as `apply(specs)`,
        keeping every other key, and send it at once: a pending config edit is lost to an older
        `cq` sharing this clone, whose sync drops what it cannot merge."""
        def change(snapshot):
            held = snapshot[CONFIG_PATH][1] if CONFIG_PATH in snapshot else ""
            value = json.loads(held) if held.strip() else {}
            merged = {**value, "specs": apply(dict(value.get("specs") or {}))}
            return ({CONFIG_PATH: json.dumps(merged, indent=2, ensure_ascii=False) + "\n"}, None)
        self._send_at_once(change, "configure", "a config edit")

    def _send_at_once(self, apply, message: str, what: str) -> None:
        """`_store` with a sync, saying when the remote could not take it that nothing stays
        behind."""
        try:
            self._store(apply, message)
        except BackendRefusal as exc:
            if exc.err.get("code") in ("sp-git-fetch-failed", "sp-git-push-failed",
                                       "sp-git-push-transport-retried"):
                exc.err["message"] += (f" — {what} is sent at once and is never kept "
                                       "pending, so nothing was saved; run it again when "
                                       f"'{self.remote}' accepts a push")
            raise

    # -- the one write path ---------------------------------------------------- #
    def _store(self, apply, message, sync: bool = True, drop: tuple = (),
               collapse: bool = False, alone: bool = False) -> dict[str, str]:
        """The one write path: `sync=False` moves only the local pending ref, `sync=True`
        sends the store to the remote. Every `apply` records the activity events of what it
        changes in the same commit (`_recording`)."""
        require_store_writes()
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
            return self._store_sync(apply, message, drop, collapse, alone)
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
            for name in changes:
                if changes[name] is not None and _is_named(name) and name not in snapshot:
                    guard_store_name(name, self.repo_root, BackendRefusal)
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
        if override:                            # the reason is a person's text, like a note's
            override = {**override, "reason": guard_store_write(
                override["reason"], self.repo_root, None, BackendRefusal)}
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

    def _merged_log(self, mine: str, theirs: str | None, drop: tuple = (),
                    sent: str | None = None) -> "_Blob | None":
        """An append-only log both sides hold: the remote file plus the local lines it lacks, by
        line id. No line leaves the remote's log, so no base is needed. None when the remote's own
        file already holds them all. `drop` leaves out the notes on those specs; `sent`, the file
        a sync has just judged, leaves out its lines: what the remote lacks of it was dropped."""
        if theirs is None and not drop and sent is None:
            return _Blob(mine)
        if theirs == mine:
            return None
        extra = [line for line in self._unsent_lines(mine, theirs, sent)
                 if not drop or _line_spec(line) not in drop]
        if not extra:
            return None
        base = self._log_texts([theirs])[theirs] if theirs else ""
        return self._put_log(activity._joined(base, extra), mine)

    def _unsent_lines(self, mine: str, *held: str | None) -> list[str]:
        """The lines of the log blob `mine` that no blob of `held` has, by text and by line id."""
        blobs = [blob for blob in held if blob]
        texts = self._log_texts([mine, *blobs])
        # `\n` alone ends a line: a text may carry U+2028, which `splitlines` breaks at.
        lines = {line for blob in blobs for line in texts[blob].split("\n")}
        ids = {_line_id(line) for line in lines} - {None}
        return [line for line in texts[mine].split("\n")
                if line and line not in lines and _line_id(line) not in ids]

    def _all_discards(self, spec_id: int, before: dict, local: dict, remote: dict) -> list[dict]:
        """`_discards` plus the unsent notes on the spec, one entry per log file with the ids. A
        name the leak gate matches is masked: the blob is what gives the text back."""
        entries = _discards(spec_id, before, local, remote)
        for path in sorted(p for p in local if p.startswith(LOG_DIRS["notes"] + "/")
                           and local[p] not in (before.get(p), remote.get(p))):
            notes = [_line_id(line) for line in self._unsent_lines(local[path], remote.get(path))
                     if _line_spec(line) == spec_id]
            if notes:
                entries.append({"path": path, "blob": local[path], "read": shell_line(
                    ["git", "cat-file", "-p", local[path]]), "notes": [n for n in notes if n]})
        try:
            pats = patterns(self.repo_root, require_denylist=False) if entries else {}
        except DenylistRefused:
            pats = patterns(generic_only=True)
        return [{**e, "path": masked_name(e["path"], pats)} for e in entries]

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

    def _merged_element(self, path: str, base: str | None, mine: str | None,
                        theirs: str | None) -> "tuple[_Blob | None, list[dict]]":
        """`(blob, conflicts)` for an element the local write and the remote both changed; the
        blob is None when the local side (its removal included) is what the replay carries."""
        if theirs == base or theirs == mine or theirs is None:
            return None, []
        if mine is None:
            return None, [{"path": path, "field": None, "kept": "removed", "replaced": "edited"}]
        texts = self._texts([b for b in (base, mine, theirs) if b])
        ident = path.rsplit("/", 1)[1].rsplit(".", 1)[0]
        was, held, now = (elements.parse(texts[b], ident) if b else None
                          for b in (base, mine, theirs))
        if held is None or now is None:
            return None, []             # a hand-broken file: the local one, whole
        merged, conflicts = elements.merge(was, held, now)
        text = elements.render(merged)
        self._algo(mine)
        blob = self._put("blob", text.encode("utf-8"))
        self._blob_text[blob] = text
        return _Blob(blob), [{"path": path, **c} for c in conflicts]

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

    def events_key(self) -> tuple[str, ...] | None:
        """The blobs of the feed, in path order: what every event of the store is read from."""
        snapshot = self._view()
        return tuple(snapshot.blobs[p] for p in sorted(snapshot)
                     if activity.path_day(p) is not None)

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
            raise _refusal("sp-git-read-only", f"the store mirror at {normalize_paths(self.mirror_dir)} is "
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
            said = f"{COMMIT_PREFIX} {'; '.join(ops)}\n\n{_WRITES_LINE}{self.pending_writes(live) + (0 if live and subject == 'reads append' else 1)}"
            commit, blobs = self._commit(base, changes, said, [parent] if parent else [], author_date=since)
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
        said, held = self._ref_lock(self.pending_ref)
        why = f"could not be written: {said}" if said else "kept moving"
        raise _refusal("sp-git-cas-exhausted",
                       f"the pending ref '{self.pending_ref}' {why} — {MAX_ATTEMPTS} local "
                       "writes lost the compare-and-swap; nothing was written",
                       attempts=MAX_ATTEMPTS, **held)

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

    def _dropped_writes(self, pending: str | None, tip: str | None, drop: tuple) -> list[dict]:
        if not (pending and drop):
            return []
        trees = [self._snapshot(c).blobs for c in (self._parent(pending), pending, tip)]
        return [{"spec": spec, **entry} for spec in drop for entry in self._all_discards(spec, *trees)]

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
            refusal.err["message"] += "\nChecked before the card was created, so no card and " \
                                      "no spec were created."
            raise refusal

    def _store_sync(self, apply, message, drop: tuple = (),
                    collapse: bool = False, alone: bool = False) -> dict[str, str]:
        """Send the store: replay the pending commit onto the remote tip T, run `apply` (the
        sync operation, or None for a bare push) on that view, and push ONE parentless commit
        with `--force-with-lease=<branch>:<T>`, so the branch always holds a single commit.

        Every attempt re-reads the pending ref; a stale lease fetches and retries up to
        `MAX_ATTEMPTS`; a remote that refuses the rewrite receives the same tree as a
        fast-forward child of T (`history: appended`), unless that tree is T's own. A sync that
        would leave the remote tree as it is pushes nothing, except a collapse `collapse` asks
        for. A spec changed on both sides refuses with both blobs and keeps the pending ref.
        Returns `path -> blob` for every text `apply` wrote; `self.last_sync` describes the
        push, with `cardFailures` when a card could not follow it. `alone` sends only what
        `apply` writes (the pending commit is neither replayed nor retired), waits 10 s at each
        step, and takes `RESERVE_ATTEMPTS` laps."""
        if self.read_only:
            raise _refusal("sp-git-read-only", f"the store mirror at {normalize_paths(self.mirror_dir)} is "
                           "read-only; nothing was written")
        self._guard_identity()
        self.last_sync = None
        self._element_conflicts = []
        self.unclosed, self._contended = None, False
        limit = {"timeout": FRESH_FETCH_S} if alone else {}    # a capture waits no longer
        attempts = RESERVE_ATTEMPTS if alone else MAX_ATTEMPTS
        tip, fetched = (self._fetch(**limit), True) if alone else self._sync_tip()
        disputed = ""      # what git said, while the last refusal was a dispute for the ref
        for attempt in range(attempts):
            if attempt:
                # Full jitter, doubling: writers that collided once must not collide again.
                pause = random.uniform(0, min(0.1 * 2 ** attempt, 1.6))
                left = time_left()
                time.sleep(pause if left is None else min(pause, left))
                try:
                    if time_left() != 0:
                        tip, fetched = self._fetch(**limit), True
                except BackendRefusal:
                    if time_left() != 0:
                        raise
                if time_left() == 0:        # the remote's rejections are the cause to report
                    raise _refusal("sp-git-deadline",
                                   f"{_OUT_OF_TIME}: remote '{self.remote}' rejected {attempt} "
                                   "attempts to push; nothing was written"
                                   + (f"; git said: {disputed}" if disputed else ""),
                                   attempts=attempt)
            tip, pending, replay = self._sync_replay(tip, fetched, drop) if not alone else \
                (tip, None, {"view": self._snapshot(tip).blobs, "changes": {}, "conflicts": []})
            self._discarded = self._dropped_writes(pending, tip, drop)
            if replay["conflicts"]:
                raise conflict_refusal(replay["conflicts"])
            changes = apply(_Tree(self, replay["view"]))[0] if apply else {}
            changes = self._prune_events({**replay["changes"], **changes},
                                         self._snapshot(tip).blobs, drop)
            if pending:
                self._guard_denylist(pending, tip, changes)
                self._guard_milestones(tip, changes, replay["changes"])
            collapsible = bool(collapse and tip and self._parent(tip))
            if not changes and not collapsible:
                self._close(pending, tip, tip)
                return {}
            subject = message() if callable(message) else message
            ops = self._ops(pending) + [f"drop {spec_id}" for spec_id in drop]
            ops += [subject] if subject and subject not in ops else []
            # A name written before the list was declared, or removed since, is still in its op.
            pats = self._list_in_force()
            text = f"{COMMIT_PREFIX} {'; '.join(masked_name(op, pats) for op in ops) or 'push'}"
            commit, blobs = self._commit(tip, changes, text, [])
            tree = self._tree(commit)
            same = tip is not None and tree == self._tree(tip)
            if same and not collapsible:
                self._close(pending, tip, tip)
                return blobs
            lease = f"--force-with-lease=refs/heads/{self.branch}:{tip or ''}"
            code, said = self._push(lease, commit, **limit)
            history = "collapsed"
            if code != 0 and "[remote rejected]" in said and not _ref_disputed(said):
                # No right to rewrite (no force push, a protected branch): append the same tree,
                # or nothing at all when the rewrite was only a collapse of T's own tree.
                if same:
                    self._close(pending, tip, tip)
                    self.last_sync = {"commit": None, "previous": tip, "history": "unchanged",
                                      "collapseRefused": True, "attempts": attempt + 1}
                    return blobs
                commit = self._git_ok("creating the commit", "commit-tree", tree,
                                      *(["-p", tip] if tip else []), "-m", text).decode().strip()
                code, said = self._push(None, commit, **limit)
                history = "appended"
            if code == 0:
                self._lift_refusal(pushed=True)
                self._absent_at = None
                self._close(pending, commit, tip)
                self.last_sync = {"commit": commit, "previous": tip, "history": history,
                                  "attempts": attempt + 1}
                self._report_element_conflicts(replay.get("elements") or [])
                failures = self._sync_cards(tip, commit)
                if failures:
                    self.last_sync["cardFailures"] = failures
                return blobs
            disputed = said.strip() if _ref_disputed(said) else ""
            refused = "[remote rejected]" in said or \
                not any(marker in said for marker in _REJECTED_MARKERS)
            # A lock that stays ends the last attempt with git's own message.
            if (refused and not disputed) or (disputed and attempt == attempts - 1):
                code_name = "sp-git-push-transport-retried" if _RETRIED_LINE in said \
                    else "sp-git-push-failed"
                raise _refusal(code_name,
                               f"pushing branch '{self.branch}' to '{self.remote}' failed: "
                               f"{said.strip() or code}; nothing was written",
                               remote=self.remote,
                               **({"unanswered": True} if code == GIT_NO_ANSWER else {}))
        raise _refusal("sp-git-cas-exhausted",
                       f"branch '{self.branch}' kept moving — {attempts} attempts were "
                       "rejected; nothing was written", attempts=attempts)

    def _guard_denylist(self, pending: str, tip: str | None, changes: dict) -> None:
        """Judge the pending names and texts about to be sent by the denylist this repository declares: one
        may have been written without it (another worker's environment, a list declared later).
        A name the remote already holds, or a line it holds in the same spec or file, is not
        judged again."""
        try:
            pats = declared_denylist(self.repo_root)
        except DenylistRefused as refused:
            raise BackendRefusal(unwritten(refused)) from None
        waiting = {path: text for path, text in changes.items() if text is not None}
        if not pats or not waiting:
            return
        remote = self._snapshot(tip).blobs
        sent: dict = {}         # the remote's blobs by spec, or by path for a file of no spec
        for path, blob in remote.items():
            sent.setdefault(_path_owner(path) or path, []).append(blob)
        texts = self._log_texts([*(v for v in waiting.values() if isinstance(v, _Blob)), *(
            blob for path in waiting for blob in sent.get(_path_owner(path) or path, ()))])
        findings, specs, loose = [], set(), {"loose_artifact": False, "loose_note": False}
        for path, value in sorted(waiting.items()):
            owner = _path_owner(path)
            held = {line for old in sent.get(owner or path, ()) for line in texts[old].splitlines()}
            # What the sync itself writes was judged only against the pending text it replaces.
            text = texts[value] if isinstance(value, _Blob) else value
            found = pending_findings(path, text, held, pats)
            if _is_named(path) and path not in remote:
                found = name_findings(path, pats) + found
            findings += found
            if not found:
                continue
            if owner is not None:
                specs.add(owner)
            elif _is_log(path) or activity.is_event_path(path):
                sent_rows = {row for old in sent.get(path, ()) for row in texts[old].split("\n")}
                about = {_line_spec(row) for row in text.split("\n") if row not in sent_rows
                         and any(p.search(part) for p in pats.values()
                                 for part in row.splitlines())}
                specs |= about - {None}
                loose["loose_note"] |= None in about
            elif not elements.is_element_path(path):
                loose["loose_artifact"] |= _is_named(path)
        if findings:
            gone = self._dropped_writes(pending, tip, tuple(sorted(specs)))
            raise BackendRefusal({**pending_refusal(
                findings, sorted(specs), **loose, ref=self.pending_ref,
                listed=discard_lines((e["spec"], e) for e in gone)), "discards": gone})

    def _guard_milestones(self, tip: str | None, changes: dict, queued: dict) -> None:
        """Refuse to send a queued spec that newly cites a milestone which the tree about to be
        pushed does not declare: it was removed after the write was made. Nothing is dropped;
        the pending writes stay until the citation is taken off."""
        if refusal := self._gone_milestones(tip, changes, queued):
            raise refusal

    def stuck_queue(self) -> dict | None:
        """The refusal the next push would answer with for a removed milestone, sending nothing."""
        if self.read_only or self._pending() is None:
            return None
        tip, _, replay = self._sync_replay(*self._sync_tip())
        refusal = self._gone_milestones(tip, replay["changes"], replay["changes"])
        return refusal.err if refusal else None

    def _gone_milestones(self, tip: str | None, changes: dict,
                         queued: dict) -> BackendRefusal | None:
        cited = [(spec_id, value) for path, value in queued.items()
                 if (spec_id := _spec_id(path)) is not None and value is not None
                 and changes.get(path) is not None]
        if not cited:
            return None
        from quenching.common.frontmatter import parse_frontmatter
        from quenching.specs.iterations import declared_milestones
        base = self._snapshot(tip)
        index = self._index(base)
        final = {**{path: _Blob(blob) for path, blob in base.blobs.items()}, **changes}

        def text(value) -> str:
            return self._texts([value])[value] if isinstance(value, _Blob) else value

        added = []
        for spec_id, value in cited:
            now = declared_milestones(parse_frontmatter(text(value)))
            was = declared_milestones(parse_frontmatter(base[index[spec_id][1]][1])) \
                if spec_id in index else []
            added += [(spec_id, m) for m in now if m not in was]
        if not added:
            return
        known = {ident for path, value in final.items()
                 if value is not None and (ident := elements.ident_of("milestone", path))}
        config = final.get(CONFIG_PATH)
        specs = _specs_namespace(text(config) if config is not None else None)
        listed = specs.get("milestones")
        if listed is None:
            from quenching.common.config import repository_document
            obj, _info, _err = repository_document(self.repo_root)
            listed = (obj.get("specs") or {}).get("milestones") if isinstance(obj, dict) else None
        known |= {str(m.get("id")).strip() for m in listed if isinstance(m, dict)} \
            if isinstance(listed, list) else set()
        gone = [(spec_id, m) for spec_id, m in added if m not in known]
        if gone:
            named = "; ".join(f"spec {spec_id} cites milestone `{m}`" for spec_id, m in gone)
            # The ids come from the shared store, and these lines are pasted: each is quoted.
            remedy = "; ".join(shell_line(["cq", "specs", "milestone", spec_id,
                                           *flag_value("--remove", m)]) for spec_id, m in gone)
            again = "; ".join(shell_line(["cq", "specs", "milestone-set", m]) + " --name <name>"
                              for m in sorted({m for _, m in gone}) if elements.valid_id(m))
            again = f" or create it again (`{again}`)" if again else ""
            tools = ", ".join(mcp_call("specs_write", verb="milestone", spec=str(spec_id),
                                       remove=[m]) for spec_id, m in gone)
            return _refusal("sp-milestone-gone", f"{named}, which no longer exists, so nothing "
                           "was sent and every pending write is kept — take it off "
                           f"(`{remedy}`){again}, then `cq specs push`. "
                           f'By MCP: {tools}, then `specs_external(verb="push"{root_arg()})`',
                           ids=sorted({spec_id for spec_id, _ in gone}), remedy=remedy)

    def _report_element_conflicts(self, conflicts: list[dict]) -> None:
        """Say which values of the remote an element write of this clone replaced."""
        if not conflicts:
            return
        self.last_sync["elementConflicts"] = conflicts
        for c in conflicts:
            print(f"warning: {said_element_conflict(c)}", file=sys.stderr)

    def _push(self, lease: str | None, commit: str,
              timeout: int | None = None) -> tuple[int, str]:
        argv = ["push", "--quiet", "--porcelain", "--no-verify",
                *([lease] if lease else []), self.remote, f"{commit}:refs/heads/{self.branch}"]
        code, out, err = self._git(*argv, timeout=timeout)
        said = out.decode("utf-8", "replace") + err
        if code != 0 and any(marker in said for marker in _TRANSPORT_MARKERS):
            # A large repository drops the single RPC post: retry once with a bigger buffer over
            # HTTP/1.1, so no agent has to invent the configuration.
            code, out, err = self._git(*_TRANSPORT_CONFIG, *argv, timeout=timeout)
            said = out.decode("utf-8", "replace") + err
            if code != 0:
                said = f"{said.rstrip()}\n{_RETRIED_LINE}"
        return code, without_credentials(said)

    unclosed: dict | None = None    # what the last sync could not close of the pending ref
    _contended = False              # it closed only after `MAX_ATTEMPTS` lost to other writers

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
                self._saw_branch = True
                self._touch_cache()
        if sent is None:
            return
        previous = sent
        for attempt in range(RESERVE_ATTEMPTS):
            code, _, why = self._git("update-ref", "-d", self.pending_ref, sent)
            if code != 0:
                try:
                    current = self._pending()
                except BackendRefusal as refused:
                    self.unclosed = self._left_open(refused.err["message"], unsent=True)
                    return
                # Only a sync deletes the pending ref (a local write keeps it, empty if need be),
                # so with none left another sync already retired what this one sent.
                if current is None:
                    return
                late, held = self._late(sent, current, pushed)
                if not late:
                    code, _, why = self._git("update-ref", "-d", self.pending_ref, current)
                else:
                    parent = pushed
                    if held:
                        # The pushed commit moved a spec under the late write: the parent keeps
                        # the document that write was based on, so the next sync judges the
                        # conflict.
                        parent, _ = self._commit(pushed, held, f"{COMMIT_PREFIX} late base",
                                                 [pushed] if pushed else [])
                    ops = [op for op in self._ops(current) if op not in self._ops(sent)]
                    commit, _ = self._commit(pushed, late,
                                             f"{COMMIT_PREFIX} {'; '.join(ops) or 'write'}",
                                             [parent] if parent else [])
                    code, _, why = self._git("update-ref", "-m", "quenching: pending write",
                                             self.pending_ref, commit, current)
            if code == 0:
                self._contended = attempt >= MAX_ATTEMPTS
                return
            if attempt >= MAX_ATTEMPTS - 1:
                # Other writers move the ref between tries and will stop; a ref that stood
                # still is held (a `.lock`), and no further try would close it.
                if current == previous or time_left() == 0:
                    break
                time.sleep(random.uniform(0, min(0.01 * 2 ** (attempt - MAX_ATTEMPTS + 1), 0.2)))
            previous = current
        self.unclosed = self._left_open(why, unsent=current != sent)

    def _left_open(self, why: str, unsent: bool) -> dict:
        """The warning of a sync whose push the remote accepted and whose pending ref could not
        be closed, said on stderr and returned for the caller's payload. A `.lock` is named and
        never removed: a live git may hold it."""
        said = [f"the remote has what was sent, but the pending ref '{self.pending_ref}' was not "
                f"closed: {' '.join(why.split()) or 'git gave no reason'}"]
        if unsent:
            said.append("writes made during the push may still be unsent — run `cq specs push` again")
        for name in (f"{self.pending_ref}.lock", "packed-refs.lock"):
            code, out, _ = self._git("rev-parse", "--git-path", name)
            path = os.path.join(self.repo_root, out.decode("utf-8", "replace").strip())
            if code == 0 and os.path.exists(path):
                said.append(f"delete `{normalize_paths(path, self.repo_root)}` once no git is "
                            "running in this repository")
        message = "; ".join(said)
        print(f"warning: {message}", file=sys.stderr)
        return {"code": "sp-git-pending-unclosed", "ref": self.pending_ref, "message": message}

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
                if _is_log(path):
                    merged = self._merged_log(local[path], pushed_tree.get(path),
                                              sent=sent_tree.get(path)) \
                        if path in local else None
                    if merged is None:
                        del changes[path]
                    else:
                        changes[path] = merged
                if elements.is_element_path(path):
                    read = sent_tree if path in sent_changed else base
                    merged, _ = self._merged_element(path, read.get(path), local.get(path),
                                                     pushed_tree.get(path))
                    if merged is not None:
                        changes[path] = merged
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
        first and answers them as `discarded`. `collapse` also rewrites a branch that holds more
        than one commit when nothing is pending (`cq specs push`); the code-side sync points
        pass False."""
        self._discarded: list[dict] = []
        dropped = tuple(int(d) for d in drop)
        self._store(None, "", drop=dropped, collapse=collapse)
        result = self.last_sync or {"commit": None, "history": "unchanged"}
        discarded = self._discarded
        for _ in range(MAX_ATTEMPTS):
            # Other writers kept the ref busy while it closed: what they wrote goes now too.
            if not self._contended or time_left() == 0:
                break
            try:
                self._store(None, "", collapse=False)
            except BackendRefusal as refused:      # the first push landed: a warning, no error
                message = ("the remote has what was sent first; the writes made meanwhile stayed "
                           f"pending: {refused.err['message']}")
                print(f"warning: {message}", file=sys.stderr)
                self.unclosed = {"code": refused.err["code"], "ref": self.pending_ref,
                                 "message": message}
                break
            if later := self.last_sync:
                cards = result.get("cardFailures", []) + later.get("cardFailures", [])
                result = {**result, **later, **({"cardFailures": cards} if cards else {})}
        if self._contended and not self.unclosed and self.pending_state() is not None:
            self.unclosed = self._left_open("other writers kept changing it", unsent=True)
        if self.unclosed:
            if dropped:
                again = shell_line(["cq", "specs", "push",
                                    *(w for d in dropped for w in ("--drop", str(d)))])
                self.unclosed["message"] += (f"; the ref may still hold the dropped writes, which "
                                             f"a plain push would send: run `{again}` again")
                print(f"warning: run `{again}` again", file=sys.stderr)
            result = {**result, "unclosed": self.unclosed}
        return {**result, "discarded": discarded} if drop else result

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

    def _list_in_force(self) -> dict:
        try:
            return patterns(self.repo_root, require_denylist=False)
        except DenylistRefused as refused:
            raise BackendRefusal(unwritten(refused)) from None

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
        pats = self._list_in_force()
        for var in ("GIT_AUTHOR_IDENT", "GIT_COMMITTER_IDENT"):
            # Read once per backend instance; the judgement below still runs on every write.
            if var not in self._idents:
                code, out, _ = self._git("var", var)
                self._idents[var] = (code, out.decode("utf-8", "replace"))
            code, text = self._idents[var]
            email = identity.ident_email(text)
            findings = scan_text(f"git var {var}", email, pats) if code == 0 else []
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


def said_element_conflict(conflict: dict) -> str:
    """The words for one value of an element both sides changed."""
    return (f"{conflict['path']}: {conflict['field'] or 'element'} changed on both sides — kept "
            f"{conflict['kept']!r}, replaced {conflict['replaced']!r}")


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


def store_delta(before: dict, after: dict, conflicted: tuple = ()) -> dict:
    """What `after` holds differently from `before`, both `path -> blob` of a view:
    `{"specs": [{"id", "change"}], "files": [path]}`; `conflicted` are spec ids changed on the
    remote that the view hides behind the unsent local text. The id counter and the activity
    feed are left out."""
    old, new = GitBackend._index(before), GitBackend._index(after)
    specs = []
    for spec_id in sorted(set(old) | set(new)):
        if spec_id not in old:
            change = "added"
        elif spec_id not in new:
            change = "removed"
        elif old[spec_id][0] != new[spec_id][0]:
            change = "archived" if new[spec_id][0] == "archive" else "reopened"
        elif before[old[spec_id][1]] != after[new[spec_id][1]] or spec_id in conflicted:
            change = "edited"
        else:
            continue
        specs.append({"id": spec_id, "change": change})
    documents = {path for index in (old, new) for _, path in index.values()}
    files = sorted(path for path in set(before) | set(after)
                   if before.get(path) != after.get(path) and path not in documents
                   and path != COUNTER_PATH and not activity.is_event_path(path))
    return {"specs": specs, "files": files}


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
                      "message": f"the git store needs a '{DEFAULT_REMOTE}' remote in {normalize_paths(repo)}; "
                                 "no spec was read or written"}
    backend = GitBackend(repo, mirror_dir=mirror_dir, remote_url=url)
    _STORES[key] = backend
    return backend, {}


def held_config(root: str) -> tuple[dict, dict | None]:
    """`(specs namespace, refusal)` for a caller `branch_config` answered {}: the refusal stands
    for a configuration that could not be read, which a write must not take for an empty one."""
    backend, err = open_git_backend(root)
    if err or backend is None:
        return {}, err
    try:
        return backend.held_config(), None                 # type: ignore[union-attr]
    except BackendRefusal as refused:
        return {}, {"code": "sp-role-policy-unread", "exit": 2,
                    "message": "the role policy could not be read from the store branch, so "
                               f"nothing was written; run it again: {refused.err['message']}"}


def branch_elements(root: str, kind: str) -> tuple[list[dict], list[str]]:
    """`(elements, unreadable ids)` for the config loader; empty when unreadable, and a refused
    read is kept for `refused_read`."""
    backend, err = open_git_backend(root)
    if err or backend is None:
        return [], []
    return backend.read_elements(kind)                     # type: ignore[union-attr]


def branch_config(root: str) -> dict:
    """The branch's specs-axis configuration for the config loader; {} when unreadable, and a
    refused read is kept for `refused_read`."""
    backend, err = open_git_backend(root)
    if err or backend is None:
        return {}
    try:
        return backend.read_config()                       # type: ignore[union-attr]
    except BackendRefusal as refused:
        backend.read_refusal = refused.err                 # type: ignore[union-attr]
        return {}


def refused_read(root: str) -> dict | None:
    """The `read_notice` of the repository's store, when this process opened one and a read of it
    stands refused until the remote answers after it (`_lift_refusal`); None otherwise."""
    backend = _STORES.get((os.path.abspath(find_repo_root(root)), ""))
    return backend.read_notice() if backend else None
