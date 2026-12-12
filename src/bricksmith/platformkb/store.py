"""The append-only record store: JSON Lines files under ``<dir>/records/<yyyy>/<mm>.jsonl``.

One record per line with sorted keys, ordered by publication date then id, so a sync that finds nothing new changes no
byte and a sync that finds something changes only the files of the months it touches. A record is never rewritten.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from bricksmith.errors import ValidationError
from bricksmith.platformkb.model import Record

if TYPE_CHECKING:
    from collections.abc import Iterable

RECORDS = "records"
_FILE = re.compile(r"^\d{4}/\d{2}\.jsonl$")


@dataclass(frozen=True)
class Appended:
    """How many records of a batch were new and how many the store already held."""

    new: int
    known: int


def _line(record: Record) -> str:
    return json.dumps(record.to_dict(), sort_keys=True, ensure_ascii=False)


def month_of(record: Record) -> str:
    """Return the ``yyyy-mm`` a record is filed under."""
    return record.published[:7]


class Store:
    """The records of one project, read and appended through plain files."""

    def __init__(self, directory: Path | str) -> None:
        """Bind the store to its directory; nothing is created until a record is appended."""
        self.directory = Path(directory)

    def _path(self, month: str) -> Path:
        year, number = month.split("-")
        return self.directory / RECORDS / year / f"{number}.jsonl"

    def load(self) -> list[Record]:
        """Return every stored record ordered by publication date then id."""
        root = self.directory / RECORDS
        if not root.is_dir():
            return []
        found: list[Record] = []
        for path in sorted(root.glob("*/*.jsonl")):
            if not _FILE.match(path.relative_to(root).as_posix()):
                continue
            for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
                if not line.strip():
                    continue
                try:
                    found.append(Record.from_dict(json.loads(line)))
                except (ValueError, KeyError, TypeError):
                    msg = f"{path.relative_to(self.directory).as_posix()}:{number} is not a platform record"
                    raise ValidationError(msg) from None
        return sorted(found, key=lambda record: record.sort_key)

    def append(self, records: Iterable[Record]) -> Appended:
        """Add the records the store does not hold yet; a known id is left exactly as stored."""
        held = {record.id for record in self.load()}
        fresh: dict[str, Record] = {}
        known = 0
        for record in records:
            if record.id in held or record.id in fresh:
                known += 1
            else:
                fresh[record.id] = record
        months: dict[str, list[Record]] = {}
        for record in fresh.values():
            months.setdefault(month_of(record), []).append(record)
        for month, added in sorted(months.items()):
            path = self._path(month)
            existing = (
                [
                    Record.from_dict(json.loads(line))
                    for line in path.read_text(encoding="utf-8").splitlines()
                    if line.strip()
                ]
                if path.is_file()
                else []
            )
            ordered = sorted([*existing, *added], key=lambda record: record.sort_key)
            _write(path, "".join(_line(record) + "\n" for record in ordered))
        return Appended(len(fresh), known)

    def find(self, identifier: str) -> Record:
        """Return the record whose id starts with ``identifier``; it must name exactly one."""
        matches = [record for record in self.load() if identifier and record.id.startswith(identifier)]
        if len(matches) != 1:
            msg = f"{identifier!r} names {len(matches)} records; give an id or a longer prefix of one"
            raise ValidationError(msg)
        return matches[0]


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(text, encoding="utf-8", newline="\n")
    temporary.replace(path)


def search(records: Iterable[Record], query: str) -> list[Record]:
    """Return the records holding every word of ``query`` in their text fields, newest first."""
    words = query.lower().split()
    if not words:
        msg = "give at least one word to search for"
        raise ValidationError(msg)
    hits = [
        record
        for record in records
        if all(
            word
            in " ".join([record.title, record.excerpt, record.stage, record.runtime or "", *record.categories]).lower()
            for word in words
        )
    ]
    return sorted(hits, key=lambda record: record.sort_key, reverse=True)
