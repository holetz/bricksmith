"""The JSON Lines ledger: append-only, ordered, filtered by routine and by time."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest

from bricksmith.errors import ValidationError
from bricksmith.routines.ledger import JsonlLedgerStore, LedgerEntry

if TYPE_CHECKING:
    from pathlib import Path


def entry(name: str, finished: str, state: str = "ok") -> LedgerEntry:
    return LedgerEntry(name, finished, finished, state, ("A1",), "1.0", "", "s")


def test_entry_round_trips() -> None:
    value = entry("doctor", "2026-01-01T00:00:00+00:00")
    assert LedgerEntry.from_dict(value.to_dict()) == value


def test_append_creates_the_file_and_rewrites_nothing(tmp_path: Path) -> None:
    store = JsonlLedgerStore.for_project(tmp_path)
    store.append(entry("doctor", "2026-01-01T00:00:00+00:00"))
    first = store._path.read_text(encoding="utf-8")  # noqa: SLF001
    store.append(entry("doctor", "2026-01-02T00:00:00+00:00", "failed"))
    text = store._path.read_text(encoding="utf-8")  # noqa: SLF001
    assert text.startswith(first)
    assert len(text.splitlines()) == 2
    assert list(json.loads(text.splitlines()[0])) == sorted(json.loads(text.splitlines()[0]))
    assert store._path == tmp_path / ".bricksmith" / "routines" / "ledger.jsonl"  # noqa: SLF001


def test_last_and_entries_filter_by_routine_and_time(tmp_path: Path) -> None:
    store = JsonlLedgerStore(tmp_path / "ledger.jsonl")
    assert store.last("doctor") is None
    assert store.entries("doctor") == []
    store.append(entry("doctor", "2026-01-01T00:00:00+00:00"))
    store.append(entry("other", "2026-01-02T00:00:00+00:00"))
    store.append(entry("doctor", "2026-01-03T00:00:00+00:00", "failed"))
    last = store.last("doctor")
    assert last is not None
    assert last.state == "failed"
    assert [e.finished for e in store.entries("doctor", since="2026-01-02T00:00:00+00:00")] == [
        "2026-01-03T00:00:00+00:00"
    ]
    assert len(store.entries("doctor")) == 2


def test_a_corrupt_line_is_a_validation_error(tmp_path: Path) -> None:
    path = tmp_path / "ledger.jsonl"
    path.write_text('{"routine": "doctor"}\n', encoding="utf-8")
    with pytest.raises(ValidationError, match="line 1"):
        JsonlLedgerStore(path).last("doctor")
