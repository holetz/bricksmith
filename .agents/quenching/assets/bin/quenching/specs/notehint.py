"""The ready-made PO note call a write's answer carries when a milestone's date is at stake.

A write by an agent that leaves a spec serving a dated milestone not delivered answers with
`noteHint`: the `specs_write(verb="note", …)` call with target, subject and refs filled, the text
left to the agent. Nothing is written to the store. It stays quiet after an agent's note on the
spec within `PASS_HOURS` and at the cap of notes per spec. It is also given once: per spec and
session within those hours, or, where the client gives no session id (an MCP server under
OpenCode), per spec within `NO_ID_MINUTES`, short so that another session loses little. What was
given is remembered in a file of the git common dir, out of the tree and of the store."""
from __future__ import annotations

import contextlib
import contextvars
import datetime as _dt
import json
import os
import re

from quenching.common.identity import current_session
from quenching.common.output import root_arg
from quenching.specs import notes as model
from quenching.specs.activity import now_utc, stamp
from quenching.specs.iterations import declared_milestones, nearest_milestone
from quenching.specs.milestone_scope import load_scope
from quenching.specs.roles import is_agent_run
from quenching.specs.schema import is_abandoned

PASS_HOURS = 6
NO_ID_MINUTES = 30
# The cap of `specs-develop/notes.md`: agent notes on a spec that are open or unread.
CAP = 3
_MEMORY = "quenching-note-hints.json"
_STAMP = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ")
_MUTED = contextvars.ContextVar("quenching_note_hint_muted", default=False)


@contextlib.contextmanager
def muted():
    """For a caller that does not show the answer: no hint, and none counted as given."""
    token = _MUTED.set(True)
    try:
        yield
    finally:
        _MUTED.reset(token)


def _named(cfg: dict, text: str) -> set[str]:
    """The milestones whose id or whole name `text` carries."""
    return {m["id"] for m in cfg.get("milestones") or []
            if any(word and re.search(rf"(?<![\w-]){re.escape(word)}(?![\w-])", text, re.I)
                   for word in (m["id"], str(m.get("name") or "").strip()))}


def _served(backend, cfg: dict, spec: str, fm: dict, text: str) -> dict | None:
    ids = set(declared_milestones(fm)) | _named(cfg, text)
    found = nearest_milestone(ids, cfg)
    if found is None:
        # Through an epic, a feature or a dependency: read the store only when nothing direct.
        found = nearest_milestone(set(load_scope(backend, cfg).for_spec(spec)), cfg)
    return found


def _remembered(backend, spec: str, moment: _dt.datetime) -> bool:
    """Whether a hint for `spec` went out to this session, or with no session id lately to
    anyone; when not, this one is remembered. Any trouble with the file is no memory, and an
    entry that is no such stamp is dropped."""
    session = current_session()
    key = f"{session} {spec}" if session else spec
    at = stamp(moment)
    kept = stamp(moment - _dt.timedelta(hours=PASS_HOURS))
    held_since = kept if session else stamp(moment - _dt.timedelta(minutes=NO_ID_MINUTES))
    try:
        code, out, _ = backend._git("rev-parse", "--git-common-dir")
        if code != 0:
            return False
        path = os.path.join(backend.repo_root, out.decode("utf-8", "replace").strip(), _MEMORY)
    except Exception:  # noqa: BLE001
        return False
    try:
        with open(path, encoding="utf-8") as handle:
            held = {k: v for k, v in json.load(handle).items()
                    if isinstance(v, str) and _STAMP.fullmatch(v) and kept <= v <= at}
    except Exception:  # noqa: BLE001 — a deeply nested file raises `RecursionError`
        held = {}
    if held.get(key, "") >= held_since:
        return True
    try:
        with open(path, "w", encoding="utf-8") as handle:
            json.dump({**held, key: at}, handle)
    except Exception:  # noqa: BLE001
        pass
    return False


def _quiet(backend, cfg: dict, root: str, spec: str, since: str) -> bool:
    from quenching.specs.commands.notes import _reader
    mine = [n for n in model.parse_notes(backend.read_log("notes"))
            if n["agent"] and (model.is_target(n, "spec", spec) or spec in n["refs"])]
    if any(n["at"] >= since for n in mine):
        return True
    reader, _ = _reader(root, cfg)
    marks = model.read_marks(backend.read_log("reads"), reader)
    waiting = model.open_ids(mine)
    return sum(n["id"] in waiting or model.is_unread(n, marks, reader) for n in mine) >= CAP


def note_hint(backend, cfg: dict, root: str, spec, fm: dict, *, subject: str = "milestone",
              text: str = "") -> dict:
    """`{"noteHint": …}` for the answer of a write on `spec`, or `{}`. The write already landed,
    so nothing here may fail it."""
    if _MUTED.get() or backend.name != "git" or not is_agent_run():
        return {}
    if not any(m.get("due") and not m.get("delivered") for m in cfg.get("milestones") or []):
        return {}
    spec = str(spec)
    try:
        milestone = _served(backend, cfg, spec, fm, text)
        if milestone is None:
            return {}
        # Read again: a caller may pass a frontmatter of its own, and an abandoned spec is
        # outside every milestone's scope (`milestone_scope`).
        info, _ = backend.read_spec(spec)
        if info and is_abandoned(info["phase"], info["frontmatter"].get("outcome")):
            return {}
        moment = now_utc()
        since = stamp(moment - _dt.timedelta(hours=PASS_HOURS))
        if _quiet(backend, cfg, root, spec, since) \
                or _remembered(backend, spec, moment):
            return {}
    except Exception:  # noqa: BLE001
        return {}
    ident = milestone["id"]
    call = (f'specs_write(verb="note", target="{spec}", subject="{subject}", '
            f'text="{model.PLACEHOLDER}", refs=[{json.dumps(ident)}]{root_arg()})')
    return {"noteHint": f"{ident} is due {milestone['due']} and spec {spec} serves it. If the PO "
                        f"could act on what you just learned, write it now: {call}; then "
                        f"specs_external(verb=\"push\"{root_arg()}). Three sentences at most, no e-mail or "
                        "person's name. Otherwise no note."}


def hint_line(hint: dict) -> str:
    """The human rendering of `note_hint`'s answer."""
    return f"\n{hint['noteHint']}" if hint else ""
