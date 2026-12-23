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

from quenching.common.dates import today
from quenching.specs import claims, roles
from quenching.specs.backends import open_backend, reset_listing_cache
from quenching.specs.backends.base import BackendRefusal, SpecBackend, transport_read_only
from quenching.specs.commands.epic import defer_lookups, deferred_lookups

# stdin, stdout and stderr belong to the process: one verb at a time redirects them.
_STDIO = threading.RLock()
# The verbs that only read (`section` with `--write` is a write), whose answer may be reused.
_READS = frozenset({"activity", "flow", "list", "rank", "schedule", "section", "show", "status"})
_ANSWERS: dict = {}    # (root, argv) -> (signature, payload as JSON)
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


def verb(root: str, argv: list[str], stdin: str | None = None) -> tuple[int, dict]:
    """`(exit, payload)` of `cq specs <argv> --json` on the store at `root`, run in this process
    the way the MCP server runs it: the same parser, role check and refusal codes as the CLI.
    Output that is not one JSON object is the refusal `sp-portal-verb`."""
    from quenching.specs.commands.cli import main
    out, err = io.StringIO(), io.StringIO()
    with _STDIO:
        reset_listing_cache()   # what another process wrote since the last verb is seen
        reading = stdin is None and argv[:1] and argv[0] in _READS and "--write" not in argv
        signature = _signature(root) if reading else None
        key = (root, tuple(argv))
        if signature is not None:
            kept = _ANSWERS.get(key)
            if kept and kept[0] == signature:
                return 0, json.loads(kept[1])
        held = sys.stdin
        sys.stdin = io.StringIO(stdin or "")
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                try:
                    # `--json` right after the verb, so an argv that ends in `-- <text>` stays text
                    code = main(["--root", root, *argv[:1], "--json", *argv[1:]])
                except SystemExit as exc:
                    code = exc.code if isinstance(exc.code, int) else 2
        finally:
            sys.stdin = held
        if signature is not None and code == 0:
            if len(_ANSWERS) >= MAX_ANSWERS:
                _ANSWERS.clear()
            _ANSWERS[key] = (signature, out.getvalue())
    try:
        payload = json.loads(out.getvalue())
    except ValueError:
        payload = None
    if not isinstance(payload, dict):
        message = (err.getvalue() or out.getvalue()).strip()[-300:] or "the verb produced no result"
        return (code or 2), {"ok": False, "code": "sp-portal-verb", "message": message}
    return (code if isinstance(code, int) else 0), payload


def open_store(root: str):
    """`(backend, refusal)`: the store of the repository at `root`, opened as `cq specs` opens it."""
    return open_backend(root)


def keep_fresh(root: str, backend, every: float = REFRESH_SECONDS) -> threading.Event:
    """Fetch the store and the reservations every `every` seconds on a daemon thread, so that no
    read waits on the network; setting the returned event stops it. A clone with no local copy of
    the store fetches once first, or the first page would be empty."""
    if hasattr(backend, "fetch_on_read"):
        if not backend.has_local_ref():
            backend.refresh_remote()
        backend.fetch_on_read = False
    claims.keep(root)
    stop = threading.Event()

    def renew() -> None:
        while not stop.is_set():
            try:
                if hasattr(backend, "refresh_remote"):
                    backend.refresh_remote()
                claims.refresh(root)
            except Exception as exc:  # noqa: BLE001 — a network failure keeps what is held
                print(f"cq portal serve: refresh failed: {type(exc).__name__}: {exc}",
                      file=sys.__stderr__)
            stop.wait(every)

    threading.Thread(target=renew, daemon=True, name="quenching-store-refresh").start()
    return stop


def pending_lookups() -> int:
    """How many PRs are still being asked for the first time."""
    lookups = deferred_lookups()
    return lookups.unanswered() if lookups else 0


def serve_in_background(root: str, backend) -> None:
    """What a long-lived server turns on so no read waits on the network."""
    defer_lookups()
    keep_fresh(root, backend)


def writes_blocked() -> str:
    """Why the store takes no write, or "" when it does."""
    if SpecBackend.read_only or transport_read_only():
        return "the specs backend is read-only"
    return ""


def guard(action: str, root: str) -> tuple[dict | None, dict | None]:
    """`(warning, refusal)` of the role policy for `action`: a person clicking, never an agent run,
    and no override from the browser."""
    return roles.guard_action(action, root, agent=False)
