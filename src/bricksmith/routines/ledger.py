"""The routine ledger: one append-only record per run, behind a store protocol; a JSON Lines file ships here."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from bricksmith._jsonl import new_line
from bricksmith.errors import ValidationError

if TYPE_CHECKING:
    from collections.abc import Mapping

LEDGER_PATH = Path(".bricksmith") / "routines" / "ledger.jsonl"


@dataclass(frozen=True)
class LedgerEntry:
    """One run of one routine: when, how it ended, the finding codes, the library version and any raised error."""

    routine: str
    started: str
    finished: str
    state: str
    codes: tuple[str, ...] = ()
    version: str = ""
    error: str = ""
    summary: str = ""

    def to_dict(self) -> dict[str, Any]:
        """Return the serializable form."""
        return {
            "codes": list(self.codes),
            "error": self.error,
            "finished": self.finished,
            "routine": self.routine,
            "started": self.started,
            "state": self.state,
            "summary": self.summary,
            "version": self.version,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> LedgerEntry:
        """Rebuild an entry from :meth:`to_dict`."""
        return cls(
            str(data["routine"]),
            str(data["started"]),
            str(data["finished"]),
            str(data["state"]),
            tuple(str(c) for c in data.get("codes", ())),
            str(data.get("version", "")),
            str(data.get("error", "")),
            str(data.get("summary", "")),
        )


class LedgerStore(Protocol):
    """Where runs are recorded; a table-backed store can follow without changing a caller."""

    def append(self, entry: LedgerEntry) -> None:
        """Record one run; nothing already recorded changes."""
        ...

    def last(self, name: str) -> LedgerEntry | None:
        """Return the latest entry of ``name``, or ``None`` when it never ran."""
        ...

    def entries(self, name: str, since: str | None = None) -> list[LedgerEntry]:
        """Return the entries of ``name`` in recorded order, those finished at or after ``since`` (ISO) when given."""
        ...


class JsonlLedgerStore:
    """A JSON Lines file: one sorted-key line per run, appended and never rewritten."""

    def __init__(self, path: Path | str) -> None:
        """Keep the path; the file and its folders are created on the first append."""
        self._path = Path(path)

    @classmethod
    def for_project(cls, root: Path | str = ".") -> JsonlLedgerStore:
        """Return the store at the project's ``.bricksmith/routines/ledger.jsonl``."""
        return cls(Path(root) / LEDGER_PATH)

    def append(self, entry: LedgerEntry) -> None:
        """Append one line."""
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with self._path.open("a", encoding="utf-8") as handle:
            handle.write(new_line(self._path) + json.dumps(entry.to_dict(), sort_keys=True) + "\n")

    def _all(self) -> list[LedgerEntry]:
        if not self._path.is_file():
            return []
        out: list[LedgerEntry] = []
        for number, line in enumerate(self._path.read_text(encoding="utf-8").splitlines(), start=1):
            if not line.strip():
                continue
            try:
                out.append(LedgerEntry.from_dict(json.loads(line)))
            except (ValueError, KeyError, TypeError):
                msg = f"{self._path}: line {number} is not a ledger entry"
                raise ValidationError(msg) from None
        return out

    def last(self, name: str) -> LedgerEntry | None:
        """Return the latest entry of ``name``."""
        found = self.entries(name)
        return found[-1] if found else None

    def entries(self, name: str, since: str | None = None) -> list[LedgerEntry]:
        """Return the entries of ``name``, optionally only those finished at or after ``since``."""
        return [e for e in self._all() if e.routine == name and (since is None or e.finished >= since)]
