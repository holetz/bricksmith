"""The triage file: which finding was acknowledged or turned into an action, so it is reported once.

``<dir>/triage.jsonl`` holds one JSON line per ``(record, item)`` pair: ``{record, item, decision, note, date}`` with
``decision`` ``ack`` or ``action``. An ``action`` line may name a spec or an issue in its note. The file is append-only;
the first line of a pair wins.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from bricksmith._jsonl import lines, new_line
from bricksmith.errors import ValidationError

if TYPE_CHECKING:
    from collections.abc import Iterable

TRIAGE_FILE = "triage.jsonl"
DECISIONS = ("ack", "action")


@dataclass(frozen=True)
class TriageEntry:
    """The decision taken on one finding."""

    record: str
    item: str
    decision: str
    note: str
    date: str

    def __post_init__(self) -> None:
        """Validate the decision."""
        if self.decision not in DECISIONS:
            msg = f"triage decision must be one of {', '.join(DECISIONS)}, got {self.decision!r}"
            raise ValidationError(msg)

    @property
    def pair(self) -> tuple[str, str]:
        """Return the ``(record id, item id)`` this entry settles."""
        return (self.record, self.item)

    def to_dict(self) -> dict[str, Any]:
        """Return the JSON form."""
        return {
            "date": self.date,
            "decision": self.decision,
            "item": self.item,
            "note": self.note,
            "record": self.record,
        }


class Triage:
    """The triage file of one store directory."""

    def __init__(self, directory: Path | str) -> None:
        """Bind to the store directory; the file is created on the first append."""
        self.path = Path(directory) / TRIAGE_FILE

    def load(self) -> dict[tuple[str, str], TriageEntry]:
        """Return the entries by pair; a pair keeps its first line."""
        if not self.path.is_file():
            return {}
        found: dict[tuple[str, str], TriageEntry] = {}
        try:
            written = lines(self.path)
        except UnicodeDecodeError:
            msg = f"{self.path.name} is not UTF-8 text"
            raise ValidationError(msg) from None
        for number, line in enumerate(written, start=1):
            if not line.strip():
                continue
            try:
                data = json.loads(line)
                entry = TriageEntry(
                    str(data["record"]), str(data["item"]), str(data["decision"]), str(data["note"]), str(data["date"])
                )
            except (ValueError, KeyError, TypeError):
                msg = f"{self.path.name}:{number} is not a triage line"
                raise ValidationError(msg) from None
            found.setdefault(entry.pair, entry)
        return found

    def append(self, entries: Iterable[TriageEntry]) -> int:
        """Add the entries whose pair is not triaged yet and return how many were written."""
        held = self.load()
        fresh: dict[tuple[str, str], TriageEntry] = {}
        for entry in entries:
            if entry.pair not in held and entry.pair not in fresh:
                fresh[entry.pair] = entry
        if fresh:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8", newline="\n") as handle:
                rows = [json.dumps(e.to_dict(), sort_keys=True, ensure_ascii=False) + "\n" for e in fresh.values()]
                handle.write(new_line(self.path) + "".join(rows))
        return len(fresh)
