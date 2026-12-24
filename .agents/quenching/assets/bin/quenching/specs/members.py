"""Read an epic's members wherever they live — this store, or another repository's git store.

A cross-repository key (`owner/repo#id`, see `parse/epics.py`) names a sibling of this
repository's `origin`: the same URL with its trailing `<owner>/<repo>` swapped. That store is
read through the read-only `GitBackend` mirror under the cache, so nothing is ever written into
either repository's `.git`. A store that cannot be read makes its keys `unreadable`, never
`missing`: a network failure is not a defect of the epic."""
from __future__ import annotations

import contextlib
import hashlib
import os
import re
import sys
import threading
import time

from quenching.common.git import unattended
from quenching.common.cache import cache_path
from quenching.common.config import find_repo_root
from quenching.specs.backends.base import BackendRefusal
from quenching.specs.backends.git import NO_FETCH_ENV, GitBackend
from quenching.specs.backends.git import origin_url as _origin_url
from quenching.specs.parse.epics import local_key, split_ref

# `<owner>/<repo>[.git][/]` at the end of a URL, after `/` or the scp-like `:`; a local-path
# remote on Windows (`C:\stores\owner\repo.git`) separates with `\`.
_TAIL_RE = re.compile(
    r"(?P<sep>[/:\\])(?P<owner>[^/:\\]+)(?P<mid>[/\\])(?P<repo>[^/\\]+?)(?P<git>\.git)?[/\\]?$")

_FOREIGN: dict[str, GitBackend] = {}
# True in a long-lived server that renews the foreign stores itself (`renew_in_background`).
_RENEWED = False
_SIGNATURES: dict[str, tuple] = {}  # url -> the signature last taken, so a check runs no git
_OPENED: dict | None = None     # url -> signature of each store read under `recording`
RENEW_SECONDS = 30.0
# A store no answer needed for this long is not renewed: three of the page's 30 s polls, so a late
# poll does not stop the renewal, and a closed or hidden page costs at most three more fetches.
IDLE_SECONDS = 90.0
# A renewal still running after this, over a mirror older than STALE_SECONDS, answers `unreadable`:
# under the 30 s, so the next poll says so. A slow remote in steady renewal stays younger than that.
OVERDUE_SECONDS = 25.0
STALE_SECONDS = 2 * RENEW_SECONDS
_USED: dict[str, float] = {}     # url -> when an answer last needed it
_STARTED: dict[str, float] = {}  # url -> when its last renewal started
_FETCHED: dict[str, float] = {}  # url -> when its mirror was last brought up to date
_RUNNING: set[str] = set()
_WAKE = threading.Event()
_clock = time.monotonic


def fetching_off() -> bool:
    return os.environ.get(NO_FETCH_ENV, "") not in ("", "0")


def renew_in_background() -> None:
    """From now on a foreign store already read is never fetched by a read: a background thread
    renews it while answers need it, and one that stands refused answers `unreadable`."""
    global _RENEWED
    if _RENEWED:
        return
    _RENEWED = True
    threading.Thread(target=_schedule, daemon=True, name="quenching-members-refresh").start()


def _schedule() -> None:
    while True:
        _WAKE.clear()
        _WAKE.wait(renew_due())


def _due(url: str, store: GitBackend) -> float:
    last = _STARTED.get(url, _FETCHED.get(url))
    return float("-inf") if last is None else last + RENEW_SECONDS


def used(urls) -> None:
    """An answer needed these stores: they stay renewed. One that is due is renewed now, and a
    first use wakes the scheduler, which sleeps with no timer while nothing is in use."""
    now = _clock()
    for url in urls:
        store = _FOREIGN.get(url)
        if store is not None:
            idle = now - _USED.get(url, float("-inf")) >= IDLE_SECONDS
            _USED[url] = now
            if url not in _RUNNING and (idle or _due(url, store) <= now):
                _WAKE.set()


def _spawn(work) -> None:
    threading.Thread(target=work, daemon=True, name="quenching-members-fetch").start()


def renew_due(spawn=_spawn) -> float | None:
    """Start the renewal of every store in use and due, each on its own so a remote that hangs
    holds only itself; the seconds until the next one is due, None when nothing is in use."""
    now, wait = _clock(), None
    for url, store in list(_FOREIGN.items()):
        # one whose first read is running fetches on its own
        if store.fetch_on_read or url in _RUNNING or now - _USED.get(url, float("-inf")) >= IDLE_SECONDS:
            continue
        left = _due(url, store) - now
        if left <= 0:
            _STARTED[url] = now
            _RUNNING.add(url)
            spawn(lambda url=url, store=store: _renew(url, store))
            left = RENEW_SECONDS
        wait = left if wait is None else min(wait, left)
    return wait


def _renew(url: str, store: GitBackend) -> None:
    try:
        if not fetching_off():
            with unattended():
                store.refresh_remote()
        _FETCHED[url] = _clock()
        _sign(url, store)    # also without a fetch: another process may have moved the mirror
    except Exception as exc:  # noqa: BLE001 — a failure keeps what is held
        print(f"cq portal serve: refresh failed: {type(exc).__name__}: {exc}", file=sys.__stderr__)
    finally:
        _RUNNING.discard(url)
        _WAKE.set()


def _overdue(url: str) -> bool:
    if url not in _RUNNING or _clock() - _STARTED[url] < OVERDUE_SECONDS:
        return False
    fetched = _FETCHED.get(url)
    return fetched is None or _clock() - fetched >= STALE_SECONDS


def _sign(url: str, store: GitBackend) -> tuple:
    _SIGNATURES[url] = signature = store.index_signature()
    return signature


def foreign_signature(url: str) -> tuple | None:
    """What a read of the foreign store at `url` depends on; None when it is not open. A store
    this process renews answers the signature of its last renewal or read, without running git."""
    store = _FOREIGN.get(url)
    if store is None:
        return None
    if _overdue(url):
        return ("overdue",)
    if not store.fetch_on_read and url in _SIGNATURES:
        return _SIGNATURES[url]
    try:
        return _sign(url, store)
    except BackendRefusal as refused:
        return (refused.err.get("code"),)


@contextlib.contextmanager
def recording():
    """Collect `{url: signature}` of the foreign stores read inside, each signature taken BEFORE
    the read, so a renewal in between never pairs an old answer with a new signature."""
    global _OPENED
    held, _OPENED = _OPENED, {}
    try:
        yield _OPENED
    finally:
        _OPENED = held


def _record(url: str, signature: tuple) -> None:
    if _OPENED is not None:
        _OPENED.setdefault(url, signature)


def origin_url(root: str | None) -> str | None:
    return _origin_url(find_repo_root(root or os.getcwd()))


def own_repo(url: str | None) -> str | None:
    """`owner/repo`, lower-cased, of a URL with that path shape; None otherwise (Azure `/_git/`)."""
    if not url or "/_git/" in url:
        return None
    m = _TAIL_RE.search(url)
    return f"{m.group('owner').lower()}/{m.group('repo').lower()}" if m else None


def sibling_url(url: str | None, repo: str) -> str | None:
    """`url` with its trailing `<owner>/<repo>` replaced by `repo`, keeping `.git` as it was."""
    if own_repo(url) is None:
        return None
    m = _TAIL_RE.search(url)
    swapped = repo.replace("/", m.group("mid"))
    return f"{url[:m.start()]}{m.group('sep')}{swapped}{m.group('git') or ''}"


_STORE_BACKENDS = ("git", "memory")


def _foreign(root: str, url: str) -> GitBackend:
    if url not in _FOREIGN:
        digest = hashlib.sha256(url.encode()).hexdigest()[:32]
        mirror = cache_path("mirrors", f"{digest}.git")
        _FOREIGN[url] = GitBackend(root, mirror_dir=mirror, remote_url=url)
    return _FOREIGN[url]


def read_members(backend, keys, root: str | None = None) -> tuple[dict, set[str]]:
    """`(members, unreadable)` for a mixed list of local and cross-repository keys: `members`
    maps every key to its info or None (absent from a store that was read), and `unreadable`
    names the keys whose store could not be read. One `read_specs` per store."""
    keys = [str(k) for k in keys]
    url = origin_url(root) if any(split_ref(k)[0] for k in keys) else None
    self_repo = own_repo(url)
    local: dict[str, str] = {}
    foreign: dict[str, dict[str, str]] = {}
    for key in keys:
        bare = local_key(key, self_repo)
        repo, spec_id = split_ref(bare)
        if repo is None:
            local[key] = bare
        else:
            foreign.setdefault(repo, {})[key] = spec_id
    members: dict = {}
    unreadable: set[str] = set()
    if local:
        got = backend.read_specs(sorted(set(local.values())))
        members.update({key: got.get(bare) for key, bare in local.items()})
    no_fetch = fetching_off()
    for repo, wanted in foreign.items():
        target = sibling_url(url, repo)
        # A tracker backend resolves nothing: its foreign members are unreadable by contract.
        if getattr(backend, "name", "git") not in _STORE_BACKENDS:
            target = None
        store = _foreign(find_repo_root(root or os.getcwd()), target) if target else None
        got = None
        if store is not None:
            # A renewal that failed leaves the old mirror behind: it is not read as good.
            late = _overdue(target)
            refused_before = _RENEWED and (late or store.read_refusal)
            try:
                if _OPENED is not None:
                    _record(target, ("overdue",) if late else _sign(target, store))
                if not (refused_before or no_fetch and not store.has_local_ref()):
                    got = store.read_specs(sorted(set(wanted.values())))
            except BackendRefusal as refused:
                _record(target, (refused.err.get("code"),))
                if _RENEWED:        # kept, so only the renewal goes to the network again
                    store.read_refusal = refused.err
                    _sign(target, store)
                else:
                    # A failed fetch still counts as fresh to this instance, which would then
                    # read an empty mirror as "missing": the next read starts from a new one.
                    _FOREIGN.pop(target, None)
            if _RENEWED:
                store.fetch_on_read = False
                if store._fetched_at is not None:       # a first read that fetched
                    _FETCHED.setdefault(target, _clock())
                used([target])
        if got is None:
            unreadable.update(wanted)
        members.update({key: (got or {}).get(spec_id) for key, spec_id in wanted.items()})
    return members, unreadable
