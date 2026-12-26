"""Triage of Genie messages: the closed set of classes and decisions, and the append-only local log.

A triage row says why a message was wrong or unanswered (``cls``) and what to do about it (``decision``). It may carry
the fix itself: ``sql`` is the corrected SQL a reviewer wrote for the question and ``instruction`` one instruction line
they propose; ``bundle genie-propose`` turns both into proposed changes to the agent declaration. Rows are only
appended; the latest row of a message is its current triage, and every earlier row stays as history.
"""

from __future__ import annotations

import json
import os
import threading
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from pathlib import Path

CLASSES: dict[str, str] = {
    "source-field": "The answer used the wrong table or column",
    "grain-measure": "The grain or the measure was wrong",
    "filter-value": "A filter value did not match the data",
    "join": "A join was missing or wrong",
    "business-logic": "A business rule is missing from the space",
    "ground-truth": "The expected answer itself is unknown or disputed",
    "conflicting-instructions": "Instructions in the space contradict each other",
    "missing-data": "The data to answer does not exist in the sources",
    "out-of-scope": "The question is outside what the space is for",
}
DECISIONS = ("fix", "backlog", "discard")
MAX_NOTE = 2000
FILE_NAME = "genie-triage.jsonl"
#: What stands for each text of a row that another person recorded, in a Databricks App.
HIDDEN = "Hidden: another person recorded this triage, and only they see its text."
_TEXTS = ("question", "sql", "instruction", "note")
_FACTS = ("at", "space", "conversation", "message", "class", "decision", "spec", "by")
_LOCK = threading.Lock()


def now() -> str:
    """Return the current UTC time as seconds-precision ISO text."""
    return datetime.now(UTC).isoformat(timespec="seconds")


class TriageStore:
    """An append-only JSON Lines file of triage rows."""

    def __init__(self, path: Path) -> None:
        """Keep the file path; nothing is created until the first append."""
        self.path = path

    def append(self, row: dict[str, Any]) -> dict[str, Any]:
        """Append ``row`` as one line (creating the directory) and return it."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n"
        with _LOCK, self.path.open("a", encoding="utf-8") as handle:
            handle.write(line)
            handle.flush()
            os.fsync(handle.fileno())
        return row

    def rows(self) -> list[dict[str, Any]]:
        """Return every row, oldest first; a damaged line is skipped."""
        if not self.path.is_file():
            return []
        found: list[dict[str, Any]] = []
        for line in self.path.read_text(encoding="utf-8").splitlines():
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(row, dict):
                found.append(row)
        return found

    def latest(self) -> dict[tuple[str, str], dict[str, Any]]:
        """Return the newest row of each ``(space, message)``."""
        return {(str(r.get("space")), str(r.get("message"))): r for r in self.rows()}


def make_row(  # noqa: PLR0913 - the fields of one row
    *, space: str, conversation: str, message: str, cls: str, decision: str, note: str, spec: str, by: str,
    question: str = "", sql: str = "", instruction: str = "",
) -> dict[str, Any]:  # fmt: skip
    """Return a validated row; raise :class:`ValueError` naming the bad field."""
    if cls not in CLASSES:
        msg = f"class must be one of {', '.join(CLASSES)}"
        raise ValueError(msg)
    if decision not in DECISIONS:
        msg = f"decision must be one of {', '.join(DECISIONS)}"
        raise ValueError(msg)
    for name, value in (("note", note), ("sql", sql), ("instruction", instruction)):
        if len(value) > MAX_NOTE:
            msg = f"{name} is longer than {MAX_NOTE} characters"
            raise ValueError(msg)
    return {
        "at": now(), "space": space, "conversation": conversation, "message": message, "class": cls,
        "decision": decision, "note": note, "spec": spec, "by": by, "question": question[:300],
        "sql": sql, "instruction": instruction,
    }  # fmt: skip


def without_text(row: dict[str, Any]) -> dict[str, Any]:
    """Return the facts of ``row`` with :data:`HIDDEN` for its texts, marked ``hidden``; a key not known is left out."""
    return {**{key: row[key] for key in _FACTS if key in row}, **dict.fromkeys(_TEXTS, HIDDEN), "hidden": True}


def parse_class(text: str) -> str | None:
    """Return the class named in a model's answer (the first closed-set word found), or ``None``."""
    lowered = text.lower()
    hits = sorted((lowered.index(name), name) for name in CLASSES if name in lowered)
    return hits[0][1] if hits else None
