"""Notes between the agents and the people who manage the work — the pure half.

A note is `{id, at, author, agent, subject, target, refs, text, replyTo, by?}`; `target` is
`{kind: spec|milestone|project, id}`. A read mark is `{id, at, note, reader, agent}`: a note is unread
for a reader who has no mark of it, so a note that arrives late is still new; their own note, or
their answer given in the chat, is never unread for them (`is_unread`). Both are lines of
the store's append-only logs (`GitBackend.append_log`); a note is never edited or deleted.

A `question` or a `decision` stays open until a person replies to it, and that reply is not itself
open: a mark does not close it,
and neither does an agent's reply, unless it declares `by: human-in-context`, the answer the
person gave in the chat.

Stdlib only and imported where a note is read or written: `status` pays for it only when the
store holds one."""
from __future__ import annotations

import json
import re

SUBJECTS = ("milestone", "dependency", "effort", "risk", "question", "decision")
ASKS = ("question", "decision")
TARGETS = ("spec", "milestone", "project")
MAX_TEXT = 600
# What a `noteHint`'s call holds where the text goes; published as is, it is no note.
PLACEHOLDER = "<fact, effect, suggestion>"
MAX_REF = 80
# The declaration that lets an agent's reply close: the person answered in the chat.
SPOKEN_BY = "human-in-context"
# A longer line is no note: a text and its refs stay far below.
MAX_LINE = 100_000
# The one reader of a store with no person in `specs.people`.
STORE_READER = "store"


def only_placeholder(text: str) -> bool:
    """A text that is nothing but a `<…>`, quoted or with a final period: a template's blank."""
    return re.fullmatch(r"<[^<>]*>", text.strip(" \t\r\n\"'`“”‘’«».")) is not None


def _note(row: dict) -> dict | None:
    target = row.get("target")
    if not (all(isinstance(row.get(k), str) for k in ("id", "at", "subject", "text"))
            and all(k in row and isinstance(row[k], (str, type(None)))
                    for k in ("author", "replyTo"))
            and isinstance(row.get("agent"), bool) and isinstance(target, dict)
            and isinstance(target.get("kind"), str) and type(target.get("id")) in (int, str)
            and isinstance(row.get("refs"), list)
            and all(isinstance(r, str) for r in row["refs"])):
        return None
    note = {k: row[k] for k in ("id", "at", "author", "agent", "subject", "refs", "text",
                                "replyTo")}
    if row.get("by") == SPOKEN_BY:
        note["by"] = SPOKEN_BY
    return {**note, "target": {"kind": target["kind"], "id": target["id"]}}


def _mark(row: dict) -> dict | None:
    if not all(isinstance(row.get(k), str) for k in ("id", "note", "reader")):
        return None
    return {k: row[k] for k in ("id", "note", "reader")}


def _objects(texts: list[str], shape) -> tuple[list[dict], int]:
    """`(rows, skipped)`: the lines of `texts` that `shape` takes, one per `id`, by `(at, id)`.
    A line a hand edit broke (no JSON, too deep, too long, not UTF-8, a field of the wrong
    type) is skipped and counted, never fatal, and stays in its file."""
    rows: dict[str, dict] = {}
    skipped = 0
    for text in texts:
        # `\n` alone ends a line: a text may carry U+2028, which `splitlines` breaks at.
        for line in text.split("\n"):
            if not line.strip():
                continue
            row = None
            if len(line) <= MAX_LINE:
                try:
                    loaded = json.loads(line)
                    row = shape(loaded) if isinstance(loaded, dict) else None
                    # A byte that is not UTF-8, or a lone surrogate, cannot be answered with.
                    json.dumps(row, ensure_ascii=False).encode("utf-8")
                except (ValueError, RecursionError):
                    row = None
            if row is None:
                skipped += 1
            else:
                rows.setdefault(row["id"], row)
    return sorted(rows.values(), key=lambda r: (r.get("at", ""), r["id"])), skipped


def parse_notes(texts: list[str]) -> list[dict]:
    return _objects(texts, _note)[0]


def skipped_lines(notes: list[str], reads: list[str] = ()) -> int:
    """How many lines of the two logs no reader takes."""
    return _objects(notes, _note)[1] + _objects(list(reads), _mark)[1]


def read_marks(texts: list[str], reader: str | None) -> set[str]:
    """The ids of the notes `reader` has a mark of; an unknown reader (None) has none."""
    return {m["note"] for m in _objects(texts, _mark)[0] if reader and m["reader"] == reader}


def _answers(note: dict) -> bool:
    """A reply in a person's own note, or one an agent declares as the person's answer."""
    return bool(note.get("replyTo")) and (not note.get("agent") or note.get("by") == SPOKEN_BY)


def answered(notes: list[dict]) -> set[str]:
    """The ids a person replied to."""
    return {n["replyTo"] for n in notes if _answers(n)}


def open_ids(notes: list[dict]) -> set[str]:
    """The questions and decisions still waiting. An answer (`_answers`) asks nothing; an
    agent's undeclared reply may ask something back, so it waits like any other question."""
    held = answered(notes)
    return {n["id"] for n in notes
            if n["subject"] in ASKS and n["id"] not in held and not _answers(n)}


def is_unread(note: dict, marks: set[str], reader: str | None) -> bool:
    """News to `reader`: no mark of theirs, and not their own word. Their agent's notes are news
    unless they carry the person's answer."""
    own = reader is not None and note.get("author") == reader \
        and (not note.get("agent") or note.get("by") == SPOKEN_BY)
    return note["id"] not in marks and not own


def is_target(note: dict, kind: str, ident: str) -> bool:
    target = note["target"]
    return target.get("kind") == kind and str(target.get("id")) == str(ident)


def spec_summary(texts: list[str], spec_id) -> dict:
    """What `status` shows of one spec: the questions and decisions still open, and the replies
    its notes received; `skipped` counts the lines of the log nothing could read. All empty:
    `{}`."""
    notes, skipped = _objects(texts, _note)
    mine = [n for n in notes if is_target(n, "spec", spec_id)]
    unanswered = open_ids(notes)
    out = {"open": [n for n in mine if n["id"] in unanswered],
           "answers": [n for n in mine if n.get("replyTo")]}
    if skipped:
        out["skipped"] = skipped
    return out if any(out.values()) else {}


def line_of(note: dict) -> str:
    who = note.get("author") or ("agent" if note.get("agent") else "—")
    reply = f" ↳ {note['replyTo']}" if note.get("replyTo") else ""
    reply += " (answered in the chat)" if note.get("by") else ""
    return (f"{note['id']}  {note['subject']}  by {who}"
            f"{' (agent)' if note.get('agent') and note.get('author') else ''}{reply}: "
            + " ".join(note["text"].split()))
