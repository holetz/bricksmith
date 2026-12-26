"""A row of the outcomes ledger that cannot be read is counted, and its requirement is never read as proven."""

from __future__ import annotations

import datetime as dt
import json
from typing import TYPE_CHECKING

import pytest

from bricksmith.quality import dimensions as dims

if TYPE_CHECKING:
    from pathlib import Path

TODAY = dt.date(2026, 12, 5)
PASSED = {"ref": "r", "status": "pass", "at": "2026-12-04"}
UNREADABLE = [
    {"ref": "r", "status": "fail", "at": "SECRET-5/12"},
    {"ref": "r", "status": "SECRET-red"},
    {"ref": "r", "at": "2026-12-05"},
    {"ref": "r", "status": "fail", "at": 0},
]
NAMELESS = ["SECRET", {"status": "fail"}, {"ref": 7, "status": "fail"}, {"ref": "", "status": "fail"}]


def judged(tmp_path: Path, rows: list[object]) -> tuple[dims.EvidenceState, int]:
    (tmp_path / "ledger.json").write_text(json.dumps(rows))
    decl = dims.parse(
        {
            "dimensions": ["a"],
            "evidence": [{"dimension": "a", "kind": "check", "ref": "r", "dataset": "s"}],
            "deadlines": {"s": "2026-12-01"},
            "ledger": "ledger.json",
        }
    )
    probe = dims.ledger_probe(decl, tmp_path)
    return dims.evaluate(decl, probe, TODAY)[0].evidence[0], probe.unreadable


@pytest.mark.parametrize("row", UNREADABLE)
@pytest.mark.parametrize("place", ["newest", "oldest", "only"])
def test_a_requirement_with_an_unreadable_row_is_not_known(tmp_path: Path, row: object, place: str) -> None:
    rows = {"newest": [PASSED, row], "oldest": [row, PASSED], "only": [row]}[place]
    found, unreadable = judged(tmp_path, rows)
    assert (found.state, found.overdue, found.observed, unreadable) == (dims.UNREAD, False, None, 1)
    assert found.reason == "1 row of the outcomes ledger for it could not be read"
    assert found.source == "ledger.json"


@pytest.mark.parametrize("row", UNREADABLE)
@pytest.mark.parametrize("place", ["before", "after"])
def test_a_failure_that_was_read_stays_failing_and_says_what_was_not(tmp_path: Path, row: object, place: str) -> None:
    failed = {"ref": "r", "status": "fail", "at": "2026-12-03"}
    found, unreadable = judged(tmp_path, [row, failed] if place == "before" else [failed, row])
    assert (found.state, found.gap, found.overdue, unreadable) == (dims.FAILING, True, True, 1)
    assert found.observed == dt.date(2026, 12, 3)
    assert found.reason == (
        "the last outcome that was read is a failure; "
        "1 row of the outcomes ledger for it could not be read; deadline 2026-12-01 passed"
    )


@pytest.mark.parametrize(
    "rows",
    [
        [{"ref": "r", "status": "fail", "at": "2026-12-01"}, PASSED],
        [PASSED, {"ref": "r", "status": "fail", "at": "2026-12-01"}],
    ],
)
def test_an_older_failure_behind_a_newer_pass_is_not_known(tmp_path: Path, rows: list[object]) -> None:
    found, _ = judged(tmp_path, [*rows, UNREADABLE[0]])
    assert (found.state, found.gap) == (dims.UNREAD, False)


def test_a_stale_pass_with_an_unreadable_row_is_not_known(tmp_path: Path) -> None:
    (tmp_path / "ledger.json").write_text(json.dumps([{**PASSED, "at": "2026-11-01"}, UNREADABLE[0]]))
    decl = dims.parse(
        {
            "dimensions": ["a"],
            "evidence": [{"dimension": "a", "kind": "freshness", "ref": "r", "max_age_days": 2}],
            "ledger": "ledger.json",
        }
    )
    found = dims.evaluate(decl, dims.ledger_probe(decl, tmp_path), TODAY)[0].evidence[0]
    assert (found.state, found.observed) == (dims.UNREAD, None)


@pytest.mark.parametrize("row", NAMELESS)
def test_a_row_that_names_no_requirement_is_counted_and_changes_none(tmp_path: Path, row: object) -> None:
    found, unreadable = judged(tmp_path, [PASSED, row])
    assert (found.state, unreadable) == (dims.PROVEN, 1)


@pytest.mark.parametrize("rows", [[], [PASSED], [{"ref": "r", "status": "pass"}], [{**PASSED, "at": ""}]])
def test_readable_rows_are_not_counted(tmp_path: Path, rows: list[object]) -> None:
    assert judged(tmp_path, rows)[1] == 0
