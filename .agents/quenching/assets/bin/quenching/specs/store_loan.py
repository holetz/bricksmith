"""What the specs pillar lends the portal (`cq` lends this module as `portal.store`).

The portal pillar never imports `specs` (`quenching.common.lent`): it borrows this module, which
opens the store through the same layer the verbs use, says whether the store takes writes, and
runs the role policy for a person clicking in the browser."""
from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import threading
import time

from quenching.common.config import find_repo_root, repository_document
from quenching.common.dates import today
from quenching.common.git import unattended
from quenching.specs import claims, members, roles
from quenching.specs.backends import open_backend, reset_listing_cache
from quenching.specs.backends.base import BackendRefusal, SpecBackend, transport_read_only
from quenching.specs.backends.git import GitBackend, origin_url
from quenching.specs.commands.epic import defer_lookups, deferred_lookups
from quenching.specs.commands.notes import _reader
from quenching.specs.commands.plan import fetch_first
from quenching.specs.config import load_config
from quenching.specs.parse import edit
from quenching.specs.parse.sections import OMITTED_LINE

# stdin, stdout and stderr belong to the process: one verb at a time redirects them.
_STDIO = threading.RLock()
# The verbs that only read (`section` with `--write` is a write), whose answer may be reused.
_READS = frozenset({"activity", "effort", "flow", "forecast", "list", "milestones", "notes", "okrs", "projects", "rank",
                    "schedule", "section", "show", "status", "steps", "waiting"})
_ANSWERS: dict = {}    # (root, argv, reader) -> (signature, foreign stores read, payload as JSON)
MAX_ANSWERS = 512
REFRESH_SECONDS = 30.0


def _signature(root: str) -> tuple | None:
    """What a read of the store at `root` depends on: the store's refs, the day, the live
    reservations, the PR answers received and the config files. None when the backend cannot
    tell when it changed."""
    backend, err = open_backend(root)
    index = None if err else getattr(backend, "index_signature", None)
    if index is None:
        return None
    try:
        refs = index()
    except BackendRefusal:
        return None
    snap = claims.snapshot(root, max_age=claims.LIST_TTL)
    held = []
    for spec_id in sorted(snap["leases"]):
        lease = claims.reading(snap, spec_id)
        held.append((spec_id, lease["holder"], lease["label"], lease["live"]))
    config = []
    for name in ("quenching.json", "quenching.local.json"):
        try:
            config.append(os.stat(os.path.join(root, ".agents", name)).st_mtime_ns)
        except OSError:
            config.append(None)
    lookups = deferred_lookups()
    return (refs, today(), tuple(held), lookups.answers if lookups else 0, tuple(config))


def _reads(argv: list[str]) -> bool:
    """`effort` reads with the spec alone and writes with any flag beside it."""
    if not argv or argv[0] not in _READS or "--write" in argv:
        return False
    return argv[0] != "effort" or len(argv) == 2


def verb(root: str, argv: list[str], stdin: str | None = None) -> tuple[int, dict]:
    """`(exit, payload)` of `cq specs <argv> --json` on the store at `root`, run in this process
    the way the MCP server runs it: the same parser, role check and refusal codes as the CLI.
    Output that is not one JSON object is the refusal `sp-portal-verb`."""
    from quenching.specs.commands.cli import main
    from quenching.specs.notehint import muted     # a panel shows no hint, so none is spent
    out, err = io.StringIO(), io.StringIO()
    with _STDIO:
        reset_listing_cache()   # what another process wrote since the last verb is seen
        reading = stdin is None and _reads(argv)
        signature = _signature(root) if reading else None
        # `notes` answers for one person: another identity never gets the kept answer
        who = _reader(root, load_config(root)) if argv[:1] == ["notes"] else None
        key = (root, tuple(argv), who)
        if signature is not None:
            kept = _ANSWERS.get(key)
            if kept and kept[0] == signature \
                    and all(members.foreign_signature(url) == was for url, was in kept[1].items()):
                members.used(kept[1])
                return 0, json.loads(kept[2])
        held = sys.stdin
        sys.stdin = io.StringIO(stdin or "")
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
                    muted(), members.recording() as foreign:
                try:
                    # `--json` right after the verb (and its subverb), so an argv that ends in `-- <text>` stays text
                    head = 2 if argv[:1] == ["link"] else 1
                    code = main(["--root", root, *argv[:head], "--json", *argv[head:]])
                except SystemExit as exc:
                    code = exc.code if isinstance(exc.code, int) else 2
        finally:
            sys.stdin = held
        # an answer built on a read that failed is asked again, never reused as good
        if signature is not None and code == 0 and '"storeRead": {' not in out.getvalue():
            if len(_ANSWERS) >= MAX_ANSWERS:
                _ANSWERS.clear()
            _ANSWERS[key] = (signature, foreign, out.getvalue())
    try:
        payload = json.loads(out.getvalue())
    except ValueError:
        payload = None
    if not isinstance(payload, dict):
        message = (err.getvalue() or out.getvalue()).strip()[-300:] or "the verb produced no result"
        return (code or 2), {"ok": False, "code": "sp-portal-verb", "message": message}
    return (code if isinstance(code, int) else 0), payload


def agent_run() -> bool:
    """Whether this server runs inside an agent: then a note written here is an agent's and closes
    no question."""
    return roles.is_agent_run()


def fetch(root: str) -> None:
    """One fetch before a write that judges what the remote holds."""
    backend, err = open_backend(root)
    if not err and backend is not None:
        fetch_first(backend)


def open_store(root: str):
    """`(backend, refusal)`: the store of the repository at `root`, opened as `cq specs` opens it."""
    return open_backend(root)


def keep_fresh(root: str, backend, every: float = REFRESH_SECONDS) -> threading.Event:
    """Fetch the store and the reservations every `every` seconds on a daemon thread, so that no
    read waits on the network; setting the returned event stops it. A clone with no local copy of
    the store fetches once first, or the first page would be empty."""
    if hasattr(backend, "fetch_on_read"):
        if not (backend.has_local_ref() or members.fetching_off()):
            with unattended():
                backend.refresh_remote()
        backend.fetch_on_read = False
    claims.keep(root)
    stop = threading.Event()

    def renew() -> None:
        while not stop.is_set():
            try:
                with unattended():
                    if hasattr(backend, "refresh_remote") and not members.fetching_off():
                        backend.refresh_remote()
                    claims.refresh(root)
            except Exception as exc:  # noqa: BLE001 — a network failure keeps what is held
                print(f"cq portal serve: refresh failed: {type(exc).__name__}: {exc}",
                      file=sys.__stderr__)
            stop.wait(every)

    threading.Thread(target=renew, daemon=True, name="quenching-store-refresh").start()
    return stop


# -- sending what the portal wrote ------------------------------------------- #
#: How long the first write waits for the ones right behind it, so they leave in one push.
SEND_DELAY = 1.5
#: A push still running after this long is said on the screen.
SLOW_AFTER = 5.0
#: What git itself prints when a remote wanted a credential it was not given.
_AUTH_SAID = ("terminal prompts disabled", "Authentication failed", "could not read Username",
              "could not read Password", "Permission denied (publickey", "Permission denied (password",
              "Permission denied (keyboard-interactive")
_SENDERS: dict = {}     # root -> _Sender
_SENDERS_LOCK = threading.Lock()


def _outbox(root: str) -> GitBackend | None:
    """A git store of its own for `root`, so sending shares no instance with the verbs and no read
    waits on the network; None when there is nothing to send to (a tracker backend, no remote)."""
    document, _, refusal = repository_document(root)
    if refusal or (document or {}).get("backend") != "git":
        return None
    repo = find_repo_root(root)
    url = origin_url(repo)
    return GitBackend(repo, remote_url=url) if url else None


def _send(root: str) -> tuple[str, str] | None:
    """Push the store branch once if anything is pending: None when it went (or there was nothing),
    else `(code, one line)`. A push that fails leaves the pending writes where they are, as does one whose pending
    ref could not be closed."""
    try:
        backend = _outbox(root)
        if backend is None or writes_blocked() or backend.pending_state() is None:
            return None
        with unattended():
            left = backend.push(collapse=False).get("unclosed")
    except BackendRefusal as exc:
        code, message = str(exc.err.get("code") or "sp-portal-send"), str(exc.err.get("message") or "")
    except Exception as exc:  # noqa: BLE001 — a background thread: the screen says it, nothing is lost
        code, message = "sp-portal-send", f"{type(exc).__name__}: {exc}"
    else:
        if not left:
            return None
        code, message = left["code"], left["message"]     # sent, and the pending ref stayed
    return _cause(code, message), " ".join(message.split())[:300]


def _cause(code: str, message: str) -> str:
    """`code`, or the narrower one of a cause git itself names; what the remote says is not read."""
    said = "\n".join(line for line in message.splitlines() if not line.lstrip().startswith("remote:"))
    if any(marker in said for marker in _AUTH_SAID):
        return "sp-portal-auth"
    if "[remote rejected]" in said and "hook declined)" in said:
        return "sp-portal-refused"
    return code


class _Sender:
    """The sends of one store: one waiting timer at a time, one push at a time."""

    def __init__(self, root: str) -> None:
        self.root = root
        self.failure: tuple[str, str] | None = None
        self.busy = 0                               # sends scheduled or running
        self.started: float | None = None           # when the push now running began
        self._waiting: threading.Timer | None = None
        self._guard, self._one = threading.Lock(), threading.Lock()

    def soon(self, delay: float) -> None:
        with self._guard:
            if self._waiting is not None and delay > 0:
                return                              # the send already waiting takes this write too
            self.busy += 1
            self._waiting = threading.Timer(delay, self._run)
            self._waiting.daemon = True
            self._waiting.start()

    def _run(self) -> None:
        with self._guard:
            if self._waiting is threading.current_thread():
                self._waiting = None
        try:
            with self._one:
                self.started = time.monotonic()
                try:
                    self.failure = _send(self.root)
                finally:
                    self.started = None
        finally:
            with self._guard:
                self.busy -= 1


def send_soon(root: str, delay: float | None = None) -> None:
    """Send the store's pending writes in the background, after `delay` (`SEND_DELAY` when None)."""
    with _SENDERS_LOCK:
        sender = _SENDERS.setdefault(root, _Sender(root))
    sender.soon(SEND_DELAY if delay is None else delay)


def send_state(root: str) -> dict | None:
    """`{sending, slow, writes, since, code, message}` while the clone holds writes the remote lacks, else None.
    What is pending is read from the store, so it survives a restart; only the last failure's
    reason lives in this process."""
    try:
        backend = _outbox(root)
        pending = None if backend is None else backend.pending_state()
    except BackendRefusal:
        return None
    if pending is None:
        return None
    sender = _SENDERS.get(root)
    code, message = (sender and sender.failure) or ("", "")
    started = sender and sender.started
    return {"sending": bool(sender and sender.busy), "slow": bool(started and time.monotonic() - started >= SLOW_AFTER),
            "writes": backend.pending_writes(pending["commit"]), "since": pending["since"], "code": code, "message": message}


def pending_lookups() -> int:
    """How many PRs are still being asked for the first time."""
    lookups = deferred_lookups()
    return lookups.unanswered() if lookups else 0


def serve_in_background(root: str, backend) -> None:
    """What a long-lived server turns on so no read waits on the network."""
    defer_lookups()
    members.renew_in_background()
    keep_fresh(root, backend)


def nested_heading(text: str) -> str | None:
    """The line of `text` that would open a section of its own inside a section body, else None: a panel asks before
    it creates the spec that would carry it."""
    return edit.nested_heading(text)


def omitted_line(text: str) -> str | None:
    """The notice of a shortened read that `text` carries, else None: asked, like `nested_heading`, before the
    spec is created."""
    found = OMITTED_LINE.search(text)
    return found.group(0).strip() if found else None


def writes_blocked() -> str:
    """Why the store takes no write, or "" when it does."""
    if SpecBackend.read_only or transport_read_only():
        return "the specs backend is read-only"
    return ""


def guard(action: str, root: str) -> tuple[dict | None, dict | None]:
    """`(warning, refusal)` of the role policy for `action`: a person clicking, never an agent run,
    and no override from the browser."""
    return roles.guard_action(action, root, agent=False)
