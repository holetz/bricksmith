"""Information-quality measures over synthetic ledgers: revisions per table and period, deliveries against deadlines."""

from __future__ import annotations

import datetime as dt
import json
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.errors import ConfigError
from bricksmith.quality import dimensions as dims
from bricksmith.quality import measures as m
from bricksmith.runner.milestones import MemoryMilestoneLedger, MilestoneEntry, declare, undo

if TYPE_CHECKING:
    from pathlib import Path

TODAY = dt.date(2026, 12, 10)


def at(day: str, hour: int = 12) -> float:
    return dt.datetime.fromisoformat(day).replace(hour=hour, tzinfo=dt.UTC).timestamp()


def row(table: str, period: str, value: Any, day: str, version: int | None = None) -> dict[str, Any]:  # noqa: ANN401
    return {"table": table, "period": period, "value": value, "at": day, "version": version}


# --- declaration ----------------------------------------------------------------------------------------------------


def test_parse_reads_the_measure_keys_and_dimensions_accepts_them() -> None:
    table = {
        "dimensions": ["timeliness"],
        "revisions": "quality/revisions.json",
        "milestones": "quality/milestones.json",
        "deliveries": [
            {"period": "2026-11", "milestone": "published", "deadline": "2026-12-05"},
            {"period": "2026-10", "milestone": "published", "deadline": dt.date(2026, 11, 5), "cause": "late input"},
        ],
    }
    dims.parse(table)  # the keys are known to the dimension declaration
    found = m.parse(table)
    assert found.revisions == "quality/revisions.json"
    assert found.milestones == "quality/milestones.json"
    assert found.deliveries == (
        m.Delivery("2026-11", "published", dt.date(2026, 12, 5)),
        m.Delivery("2026-10", "published", dt.date(2026, 11, 5), "late input"),
    )


def test_parse_without_measure_keys_is_empty() -> None:
    assert m.parse({"dimensions": ["x"]}) == m.MeasuresDeclaration()


@pytest.mark.parametrize(
    ("table", "message"),
    [
        ({"deliveries": {"period": "p"}}, "deliveries must be an array"),
        ({"deliveries": ["x"]}, "delivery #1 must be a table"),
        ({"deliveries": [{"period": "p", "milestone": "m", "deadline": "2026-12-01", "owner": "x"}]}, "unknown keys"),
        ({"deliveries": [{"period": "p", "milestone": "m", "deadline": "soon"}]}, "deadline must be a YYYY-MM-DD"),
        ({"deliveries": [{"period": "", "milestone": "m", "deadline": "2026-12-01"}]}, "period must be a non-empty"),
        ({"deliveries": [{"period": "p", "milestone": "m", "deadline": "2026-12-01", "cause": 3}]}, "cause must be"),
        (
            {"deliveries": [{"period": "p", "milestone": "m", "deadline": "2026-12-01"}] * 2},
            "must not repeat a period and milestone: delivery #1, #2",
        ),
        ({"revisions": 3}, "revisions must be a file path"),
        ({"milestones": ["a"]}, "milestones must be a file path"),
    ],
)
def test_parse_refuses_a_bad_declaration(table: dict[str, Any], message: str) -> None:
    with pytest.raises(ConfigError, match=message) as raised:
        m.parse(table)
    assert "[portal.quality]" in str(raised.value)


# --- revisions ------------------------------------------------------------------------------------------------------


def test_revisions_compare_the_first_published_with_the_latest_value_per_table_and_period() -> None:
    report = m.revisions(
        [
            row("sales", "2026-11", 110.0, "2026-12-03", 8),
            row("sales", "2026-11", 100, "2026-12-01", 7),
            row("sales", "2026-11", 105, "2026-12-02", 7),
            row("sales", "2026-10", 50, "2026-11-01", 4),
            row("visits", "2026-11", 0, "2026-12-01"),
            row("visits", "2026-11", 3, "2026-12-04"),
        ]
    )
    assert [t.table for t in report.tables] == ["sales", "visits"]
    sales = report.tables[0]
    assert [p.period for p in sales.periods] == ["2026-10", "2026-11"]
    october, november = sales.periods
    assert (october.revisions, october.deviation, october.relative, october.changed) == (0, 0, 0, False)
    assert (november.first.value, november.first.version, november.revised.value, november.revised.version) == (
        100,
        7,
        110,
        8,
    )
    assert november.revisions == 2
    assert november.deviation == 10
    assert november.relative == pytest.approx(0.1)
    assert (sales.revised, sales.max_relative) == (1, pytest.approx(0.1))
    visits = report.tables[1]
    assert visits.periods[0].relative is None  # first value zero: no relative deviation
    assert (visits.revised, visits.max_relative) == (1, None)
    payload = report.payload()
    assert payload["unreadable"] == 0
    assert payload["tables"][0]["periods"][1] == {
        "period": "2026-11", "first": 100, "first_at": "2026-12-01", "first_version": 7, "revised": 110,
        "revised_at": "2026-12-03", "revised_version": 8, "revisions": 2, "deviation": 10,
        "relative": pytest.approx(0.1), "changed": True,
    }  # fmt: skip


def test_a_same_day_revision_is_ordered_by_its_published_version() -> None:
    report = m.revisions([row("t", "p", 2, "2026-12-01", 3), row("t", "p", 1, "2026-12-01", 2)])
    period = report.tables[0].periods[0]
    assert (period.first.value, period.revised.value) == (1, 2)


def test_a_same_day_revision_without_a_version_keeps_the_ledger_order() -> None:
    report = m.revisions([row("t", "p", 100, "2026-11-05", 7), row("t", "p", 110, "2026-11-05")])
    period = report.tables[0].periods[0]
    assert (period.first.value, period.revised.value, period.deviation) == (100, 110, 10)


@pytest.mark.parametrize(
    "bad",
    [
        "text",
        {"table": "", "period": "p", "value": 1, "at": "2026-12-01"},
        {"table": "t", "period": "p", "value": "1", "at": "2026-12-01"},
        {"table": "t", "period": "p", "value": True, "at": "2026-12-01"},
        {"table": "t", "period": "p", "value": float("nan"), "at": "2026-12-01"},
        {"table": "t", "period": "p", "value": 1, "at": "yesterday"},
        {"table": "t", "period": "p", "value": 1, "at": "2026-12-01", "version": "7"},
    ],
)
def test_an_unreadable_revision_row_is_counted_not_measured(bad: object) -> None:
    report = m.revisions([bad, row("t", "p", 1, "2026-12-01")])
    assert report.unreadable == 1
    assert report.tables[0].periods[0].revisions == 0


def test_read_revisions_of_an_absent_or_broken_file_is_empty(tmp_path: Path) -> None:
    assert m.read_revisions(tmp_path / "none.json") == m.RevisionReport()
    (tmp_path / "broken.json").write_text("{")
    assert m.read_revisions(tmp_path / "broken.json") == m.RevisionReport()


def test_record_revision_previews_unless_applied_and_appends(tmp_path: Path) -> None:
    ledger = tmp_path / "quality" / "revisions.json"
    preview = m.record_revision(ledger, "sales", "2026-11", 100, version=7, at=dt.date(2026, 12, 1))
    assert preview == {"table": "sales", "period": "2026-11", "value": 100.0, "version": 7, "at": "2026-12-01"}
    assert not ledger.exists()
    m.record_revision(ledger, "sales", "2026-11", 100, version=7, at=dt.date(2026, 12, 1), apply=True)
    m.record_revision(ledger, "sales", "2026-11", 104, version=9, at=dt.date(2026, 12, 3), apply=True)
    assert len(json.loads(ledger.read_text())) == 2
    period = m.read_revisions(ledger).tables[0].periods[0]
    assert (period.first.value, period.revised.value, period.deviation) == (100, 104, 4)


def test_record_revision_refuses_a_bad_row_or_a_foreign_file(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="needs a table"):
        m.record_revision(tmp_path / "r.json", " ", "p", 1)
    with pytest.raises(ConfigError, match="finite value"):
        m.record_revision(tmp_path / "r.json", "t", "p", float("inf"))
    foreign = tmp_path / "foreign.json"
    foreign.write_text('{"keep": true}')
    with pytest.raises(ConfigError, match="not a JSON list"):
        m.record_revision(foreign, "t", "p", 1, apply=True)
    assert json.loads(foreign.read_text()) == {"keep": True}


# --- deliveries -----------------------------------------------------------------------------------------------------


def ledger_with(*declarations: tuple[str, str, str]) -> MemoryMilestoneLedger:
    ledger = MemoryMilestoneLedger()
    for period, milestone, day in declarations:
        declare(ledger, period, milestone, author="ops", evidence="checked", apply=True, now=at(day))
    return ledger


def entries(ledger: MemoryMilestoneLedger, *periods: str) -> list[Any]:
    return [e for p in periods for e in ledger.entries(p)]


def test_deliveries_answer_on_time_late_pending_and_overdue_with_delay_and_cause() -> None:
    declared = [
        m.Delivery("2026-09", "published", dt.date(2026, 10, 5)),
        m.Delivery("2026-10", "published", dt.date(2026, 11, 5), "upstream file arrived late"),
        m.Delivery("2026-11", "published", dt.date(2026, 12, 5)),
        m.Delivery("2026-12", "published", dt.date(2027, 1, 5)),
        m.Delivery("2026-08", "published", dt.date(2026, 9, 5)),
    ]
    ledger = ledger_with(
        ("2026-09", "published", "2026-10-05"),
        ("2026-10", "published", "2026-11-08"),
        ("2026-08", "published", "2026-09-07"),
    )
    found = m.deliveries(declared, entries(ledger, "2026-08", "2026-09", "2026-10"), TODAY)
    assert [(d.state, d.delay_days, d.uncaused) for d in found] == [
        (m.ON_TIME, 0, False),
        (m.LATE, 3, False),
        (m.OVERDUE, 5, True),
        (m.PENDING, 0, False),
        (m.LATE, 2, True),
    ]
    assert found[1].payload() == {
        "period": "2026-10", "milestone": "published", "deadline": "2026-11-05", "cause": "upstream file arrived late",
        "state": "late", "delivered": "2026-11-08", "author": "ops", "delay_days": 3, "uncaused": False,
    }  # fmt: skip
    assert found[2].delivered is None


def test_an_undone_declaration_does_not_deliver() -> None:
    ledger = ledger_with(("2026-11", "published", "2026-12-01"))
    undo(ledger, "2026-11", "published", author="ops", reason="wrong figures", apply=True, now=at("2026-12-02"))
    found = m.deliveries([m.Delivery("2026-11", "published", dt.date(2026, 12, 5))], ledger.entries("2026-11"), TODAY)
    assert (found[0].state, found[0].delay_days) == (m.OVERDUE, 5)


def test_read_milestones_takes_entries_or_a_status_payload(tmp_path: Path) -> None:
    ledger = ledger_with(("2026-11", "published", "2026-12-01"))
    rows = [e.to_dict() for e in ledger.entries("2026-11")]
    (tmp_path / "list.json").write_text(json.dumps([*rows, {"period": "2026-11"}, "noise"]))
    (tmp_path / "status.json").write_text(json.dumps({"period": "2026-11", "entries": rows}))
    (tmp_path / "broken.json").write_text("[")
    (tmp_path / "other.json").write_text('{"period": "2026-11"}')
    assert m.read_milestones(tmp_path / "list.json") == ledger.entries("2026-11")
    assert m.read_milestones(tmp_path / "status.json") == ledger.entries("2026-11")
    assert m.milestone_entries(tmp_path / "list.json") == (ledger.entries("2026-11"), 2)
    with pytest.raises(ConfigError, match=r"broken\.json is not valid JSON"):
        m.read_milestones(tmp_path / "broken.json")
    with pytest.raises(ConfigError, match=r"other\.json holds no list of entries"):
        m.read_milestones(tmp_path / "other.json")
    assert m.read_milestones(tmp_path / "absent.json") == []


def test_a_milestone_entry_with_an_out_of_range_time_yields_nothing(tmp_path: Path) -> None:
    ledger = ledger_with(("2026-11", "published", "2026-12-01"))
    good = ledger.entries("2026-11")[0]
    bad = {**good.to_dict(), "at": 1e18, "entry_id": "bad"}
    path = tmp_path / "huge.json"
    path.write_text(json.dumps([bad, good.to_dict()]))
    entries = m.read_milestones(path)
    assert entries == [good]
    raw = [MilestoneEntry.from_dict(bad)]
    found = m.deliveries([m.Delivery("2026-11", "published", dt.date(2026, 12, 5))], raw, TODAY)
    assert (found[0].state, found[0].delay_days) == (m.OVERDUE, 5)


def _undo_with_time(declaration: MilestoneEntry, stamp: float) -> MilestoneEntry:
    return MilestoneEntry(
        declaration.period, declaration.milestone, "undo", "ops", stamp, "wrong", "undo-1", undoes=declaration.entry_id
    )


@pytest.mark.parametrize("stamp", [1e18, float("inf"), float("nan")])
def test_an_undo_with_an_unrepresentable_time_still_cancels_its_declaration(stamp: float) -> None:
    ledger = ledger_with(("2026-11", "published", "2026-12-01"))
    raw = [*ledger.entries("2026-11"), _undo_with_time(ledger.entries("2026-11")[0], stamp)]
    found = m.deliveries([m.Delivery("2026-11", "published", dt.date(2026, 12, 5))], raw, TODAY)
    assert (found[0].state, found[0].delay_days) == (m.OVERDUE, 5)


def test_read_milestones_keeps_an_undo_with_an_unrepresentable_time(tmp_path: Path) -> None:
    ledger = ledger_with(("2026-11", "published", "2026-12-01"))
    good = ledger.entries("2026-11")[0]
    undo_row = _undo_with_time(good, 1e18).to_dict()
    bad_declaration = {**good.to_dict(), "at": 1e18, "entry_id": "bad"}
    path = tmp_path / "ledger.json"
    path.write_text(json.dumps([good.to_dict(), undo_row, bad_declaration]))
    entries_read = m.read_milestones(path)
    assert [e.entry_id for e in entries_read] == [good.entry_id, "undo-1"]
    found = m.deliveries([m.Delivery("2026-11", "published", dt.date(2026, 12, 5))], entries_read, TODAY)
    assert (found[0].state, found[0].delay_days) == (m.OVERDUE, 5)


def _delta_rows(*rows: MilestoneEntry) -> list[MilestoneEntry]:
    return sorted(rows, key=lambda e: (e.at, e.entry_id))


def test_deliveries_close_a_milestone_the_gate_closes_where_the_store_gives_no_append_order() -> None:
    t0 = at("2026-12-01")
    rows = _delta_rows(
        MilestoneEntry("2026-11", "published", "declare", "ops", t0, "e", "d1"),
        MilestoneEntry("2026-11", "published", "undo", "ops", t0 + 10, "wrong", "u1", undoes="d1"),
        MilestoneEntry("2026-11", "published", "declare", "ops", t0 + 20, "e", "d2"),
    )
    declared = [m.Delivery("2026-11", "published", dt.date(2026, 12, 5))]

    found = m.deliveries(declared, rows, TODAY)

    assert (found[0].state, found[0].delay_days) == (m.OVERDUE, 5)
    assert "append order" in found[0].closed
    assert m.deliveries(declared, rows, TODAY, append_ordered=True)[0].state == m.ON_TIME


def test_deliveries_close_a_milestone_whose_cancelled_declaration_has_an_implausible_clock() -> None:
    t0 = at("2026-12-01")
    rows = [
        MilestoneEntry("2026-11", "published", "declare", "ops", 1e18, "e", "d1"),
        MilestoneEntry("2026-11", "published", "declare", "ops", t0, "e", "d2"),
        MilestoneEntry("2026-11", "published", "undo", "ops", t0 + 10, "wrong", "u1", undoes="d1"),
    ]
    declared = [m.Delivery("2026-11", "published", dt.date(2026, 12, 5))]

    for ordered_by_append in (True, False):
        found = m.deliveries(declared, rows, TODAY, append_ordered=ordered_by_append)
        assert found[0].state == m.OVERDUE, ordered_by_append
