"""The append-only triage file."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest

from bricksmith.errors import ValidationError
from bricksmith.platformkb.triage import Triage, TriageEntry

if TYPE_CHECKING:
    from pathlib import Path


def entry(record: str, decision: str = "ack", note: str = "n") -> TriageEntry:
    return TriageEntry(record, "item", decision, note, "2026-12-09")


def test_missing_file_is_empty(tmp_path: Path) -> None:
    assert Triage(tmp_path).load() == {}


def test_append_writes_sorted_lines_and_skips_known_pairs(tmp_path: Path) -> None:
    triage = Triage(tmp_path)
    assert triage.append([entry("a"), entry("a", note="dup"), entry("b", "action", "spec #1")]) == 2
    assert triage.append([entry("a", note="again")]) == 0
    lines = (tmp_path / "triage.jsonl").read_text(encoding="utf-8").splitlines()
    assert [json.loads(line)["record"] for line in lines] == ["a", "b"]
    assert list(json.loads(lines[0])) == sorted(json.loads(lines[0]))
    assert triage.load()[("a", "item")].note == "n"


def test_unknown_decision_is_refused() -> None:
    with pytest.raises(ValidationError):
        entry("a", "later")


def test_a_bad_line_is_refused(tmp_path: Path) -> None:
    (tmp_path / "triage.jsonl").write_text("{}\n", encoding="utf-8")
    with pytest.raises(ValidationError):
        Triage(tmp_path).load()
