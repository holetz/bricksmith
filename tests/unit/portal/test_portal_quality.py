"""The ``quality`` panel over synthetic declarations: grid, summary, unavailable reasons and the gap-spec write."""

from __future__ import annotations

import datetime as dt
import json
from dataclasses import replace
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.app.guards import Refused
from bricksmith.portal.config import PortalConfig
from bricksmith.portal.panel import PortalContext, WrongSetting, check
from bricksmith.portal.panels.quality import PANEL, Quality
from bricksmith.portal.registry import BUILTINS, Registry
from bricksmith.portal.work import WorkConflictError, WorkError
from tests.fixtures.portal_clock import AHEAD, BEHIND, clock_at
from tests.unit.portal.test_portal_models import FakeWork

if TYPE_CHECKING:
    from pathlib import Path

TODAY = dt.date(2026, 12, 5)


def declaration(**more: Any) -> dict[str, Any]:  # noqa: ANN401 - TOML values
    return {
        "dimensions": ["completeness", "timeliness", "traceability"],
        "ledger": "ledger.json",
        "deadlines": {"sales": "2026-12-01"},
        "evidence": [
            {"id": "c1", "dimension": "completeness", "kind": "check", "ref": "no_nulls", "dataset": "sales"},
            {"id": "t1", "dimension": "timeliness", "kind": "freshness", "ref": "sales_fresh", "max_age_days": 2},
            {"id": "d1", "dimension": "timeliness", "kind": "document", "ref": "docs/sla.md"},
        ],
        **more,
    }


def project(tmp_path: Path, rows: list[dict[str, Any]] | None = None) -> Path:
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "sla.md").write_text("sla")
    (tmp_path / "ledger.json").write_text(json.dumps(rows or []))
    return tmp_path


def context(root: Path, table: dict[str, Any] | None = None, **fields: Any) -> PortalContext:  # noqa: ANN401
    tables = {"quality": declaration() if table is None else table}
    return PortalContext(root, replace(PortalConfig(), tables=tables), **fields)


def panel(work: FakeWork | None = None) -> Quality:
    return Quality(lambda _ctx: work or FakeWork(), lambda: TODAY)  # type: ignore[arg-type,return-value]


def test_the_panel_keeps_the_contract_and_is_registered() -> None:
    assert check(PANEL) is None
    assert PANEL.section == "engineering"
    assert "bricksmith.portal.panels.quality" in BUILTINS
    assert "quality" in [p.id for p in Registry.load(plugins=[]).panels]
    assert PANEL.screen is not None
    assert PANEL.screen.is_file()
    assert "gap-spec" in PANEL.writes()
    assert PANEL.writes()["gap-spec"].role == "operator"


def test_a_missing_or_invalid_declaration_says_why(tmp_path: Path) -> None:
    bare = PortalContext(tmp_path, PortalConfig())
    assert "no dimensions declared" in (PANEL.available(bare) or "")
    assert "undeclared dimension" in (
        PANEL.available(
            context(tmp_path, {"dimensions": ["a"], "evidence": [{"dimension": "b", "kind": "check", "ref": "r"}]})
        )
        or ""
    )
    assert PANEL.available(context(tmp_path)) is None


def test_grid_shows_dimensions_evidence_gaps_and_uncovered(tmp_path: Path) -> None:
    root = project(tmp_path, [{"ref": "sales_fresh", "status": "pass", "at": "2026-11-20"}])
    grid = panel().grid(context(root), {})
    states = {d["name"]: d["state"] for d in grid["dimensions"]}
    assert states == {"completeness": "missing", "timeliness": "stale", "traceability": "uncovered"}
    assert [g["id"] for g in grid["gaps"]] == ["c1", "t1"]
    assert grid["gaps"][0]["overdue"] is True
    assert grid["uncovered"] == ["traceability"]
    assert grid["ledger"] == "ledger.json"
    assert grid["deadlines"] == {"sales": "2026-12-01"}
    document = grid["dimensions"][1]["evidence"][1]
    assert (document["id"], document["state"], document["source"]) == ("d1", "proven", "docs/sla.md")


def test_summary_states(tmp_path: Path) -> None:
    root = project(tmp_path)
    attention = panel().summary(context(root))
    assert attention.state == "attention"
    assert "0 of 3 dimensions proven" in attention.text
    (root / "ledger.json").write_text(json.dumps([{"ref": "no_nulls", "status": "fail", "at": "2026-12-05"}]))
    assert panel().summary(context(root)).state == "critical"
    clean = {
        "dimensions": ["completeness"],
        "ledger": "ledger.json",
        "evidence": [{"id": "c1", "dimension": "completeness", "kind": "check", "ref": "ok"}],
    }
    (root / "ledger.json").write_text(json.dumps([{"ref": "ok", "status": "pass", "at": "2026-12-05"}]))
    assert panel().summary(context(root, clean)).state == "ok"


def test_gap_spec_for_an_evidence_and_for_an_uncovered_dimension(tmp_path: Path) -> None:
    work = FakeWork()
    root = project(tmp_path)
    assert panel(work).gap_spec(context(root), {"evidence": "c1"}) == {"ok": True, "spec": "301"}
    assert panel(work).gap_spec(context(root), {"dimension": "traceability"}) == {"ok": True, "spec": "301"}
    assert work.calls[0][0] == "Close the completeness gap: no_nulls"
    assert "dataset `sales`" in work.calls[0][1]
    assert work.calls[1][0] == "Cover the traceability quality dimension"


@pytest.mark.parametrize(
    ("body", "status"),
    [
        ({}, 422),
        ({"evidence": "nope"}, 404),
        ({"evidence": "d1"}, 404),
        ({"dimension": "completeness"}, 404),
        ({"dimension": "x"}, 404),
    ],
)
def test_gap_spec_refuses_bad_requests(tmp_path: Path, body: dict[str, Any], status: int) -> None:
    with pytest.raises(Refused) as refused:
        panel().gap_spec(context(project(tmp_path)), body)
    assert refused.value.status == status


def test_gap_spec_refuses_a_viewer_and_maps_store_errors(tmp_path: Path) -> None:
    root = project(tmp_path)
    with pytest.raises(Refused) as denied:
        panel().gap_spec(context(root, role="viewer"), {"evidence": "c1"})
    assert denied.value.status == 403
    with pytest.raises(Refused) as readonly:
        panel().gap_spec(context(root, extras={"read_only": True}), {"evidence": "c1"})
    assert readonly.value.status == 403
    work = FakeWork()
    work.error = WorkConflictError("sp-conflict")
    with pytest.raises(Refused) as conflict:
        panel(work).gap_spec(context(root), {"evidence": "c1"})
    assert conflict.value.status == 409
    work.error = WorkError("work-read-only")
    with pytest.raises(Refused) as locked:
        panel(work).gap_spec(context(root), {"evidence": "c1"})
    assert locked.value.status == 403
    work.error = WorkError("sp-bad", "nope")
    with pytest.raises(Refused) as bad:
        panel(work).gap_spec(context(root), {"evidence": "c1"})
    assert (bad.value.status, bad.value.message) == (422, "sp-bad: nope")
    with pytest.raises(Refused) as invalid:
        panel().gap_spec(PortalContext(root, PortalConfig()), {"evidence": "c1"})
    assert invalid.value.status == 422


def stamp(day: str) -> float:
    return dt.datetime.fromisoformat(day).replace(hour=9, tzinfo=dt.UTC).timestamp()


def milestone(period: str, day: str, entry_id: str) -> dict[str, Any]:
    return {
        "period": period, "milestone": "published", "action": "declare", "author": "ops", "at": stamp(day),
        "evidence": "figures checked", "entry_id": entry_id, "undoes": "",
    }  # fmt: skip


def measured(**more: Any) -> dict[str, Any]:  # noqa: ANN401 - TOML values
    keys: dict[str, Any] = {
        "revisions": "quality/revisions.json",
        "milestones": "quality/milestones.json",
        "deliveries": [
            {"period": "2026-10", "milestone": "published", "deadline": "2026-11-05"},
            {"period": "2026-11", "milestone": "published", "deadline": "2026-12-03", "cause": "upstream file late"},
            {"period": "2026-09", "milestone": "published", "deadline": "2026-10-05"},
        ],
    }
    return declaration(**{**keys, **more})


def measured_project(tmp_path: Path) -> Path:
    root = project(tmp_path)
    (root / "quality").mkdir()
    revisions = [
        {"table": "sales", "period": "2026-11", "value": 200, "version": 7, "at": "2026-12-01"},
        {"table": "sales", "period": "2026-11", "value": 210, "version": 9, "at": "2026-12-04"},
        {"table": "visits", "period": "2026-11", "value": 40, "version": 2, "at": "2026-12-01"},
        {"table": "sales", "value": 1},
    ]
    (root / "quality" / "revisions.json").write_text(json.dumps(revisions))
    entries = [milestone("2026-10", "2026-11-05", "a1"), milestone("2026-09", "2026-10-08", "a2")]
    (root / "quality" / "milestones.json").write_text(json.dumps({"period": "any", "entries": entries}))
    return root


def test_grid_carries_the_revision_and_delivery_measures(tmp_path: Path) -> None:
    grid = panel().grid(context(measured_project(tmp_path), measured()), {})
    revisions = grid["revisions"]
    assert (revisions["ledger"], revisions["unreadable"]) == ("quality/revisions.json", 1)
    sales, visits = revisions["tables"]
    assert (sales["table"], sales["revised"], sales["max_relative"]) == ("sales", 1, pytest.approx(0.05))
    period = sales["periods"][0]
    assert (period["first"], period["first_version"], period["revised"], period["revised_version"]) == (200, 7, 210, 9)
    assert (visits["table"], visits["revised"]) == ("visits", 0)
    deliveries = grid["deliveries"]
    assert deliveries["milestones"] == "quality/milestones.json"
    found = [(d["period"], d["state"], d["delay_days"], d["cause"], d["uncaused"]) for d in deliveries["items"]]
    assert found == [
        ("2026-10", "on_time", 0, "", False),
        ("2026-11", "overdue", 2, "upstream file late", False),
        ("2026-09", "late", 3, "", True),
    ]


def test_without_measure_keys_the_grid_has_empty_measures(tmp_path: Path) -> None:
    root = project(tmp_path)
    grid = panel().grid(context(root), {})
    assert grid["revisions"] == {"tables": [], "unreadable": 0, "ledger": "", "unread": ""}
    assert grid["deliveries"] == {"items": [], "milestones": "", "unmeasured": ""}
    assert "deliveries" not in panel().summary(context(root)).text


def test_summary_counts_late_deliveries_and_an_uncaused_delay_needs_attention(tmp_path: Path) -> None:
    root = measured_project(tmp_path)
    (root / "ledger.json").write_text(json.dumps([{"ref": "ok", "status": "pass", "at": "2026-12-05"}]))
    clean = {
        "dimensions": ["completeness"],
        "ledger": "ledger.json",
        "evidence": [{"id": "c1", "dimension": "completeness", "kind": "check", "ref": "ok"}],
        "milestones": "quality/milestones.json",
    }
    caused = [{"period": "2026-09", "milestone": "published", "deadline": "2026-10-05", "cause": "late input"}]
    ok = panel().summary(context(root, {**clean, "deliveries": caused}))
    assert ok.state == "ok"
    assert "1 of 1 deliveries late or overdue, 0 without a cause" in ok.text
    uncaused = [{"period": "2026-09", "milestone": "published", "deadline": "2026-10-05"}]
    late = panel().summary(context(root, {**clean, "deliveries": uncaused}))
    assert late.state == "attention"
    assert "1 without a cause" in late.text


def test_measure_files_outside_the_project_are_not_read(tmp_path: Path) -> None:
    (tmp_path / "inside").mkdir()
    root = measured_project(tmp_path / "inside")
    (tmp_path / "outside.json").write_text(json.dumps([{"table": "t", "period": "p", "value": 1, "at": "2026-12-01"}]))
    for key in ("revisions", "milestones"):
        ctx = context(root, measured(**{key: "../outside.json"}))
        reason = panel().available(ctx)
        assert isinstance(reason, WrongSetting)
        assert f"{key} must be a file inside the project" in reason
        with pytest.raises(Refused, match="inside the project"):
            panel().grid(ctx, {})


@pytest.mark.parametrize(
    ("milestones", "why", "state"),
    [
        ("", "no milestones file declared", "ok"),  # nobody asked for a measure
        ("quality/gone.json", "the milestones file was not found", "unknown"),
        ("quality/cut.json", "the milestones file is not valid JSON", "unknown"),
        ("quality/odd.json", "the milestones file holds no list of entries", "unknown"),
        ("quality/row.json", "1 entry of the milestones file could not be read", "unknown"),
    ],
)
def test_deliveries_without_a_milestones_file_read_whole_are_not_measured(
    tmp_path: Path, milestones: str, why: str, state: str
) -> None:
    root = measured_project(tmp_path)
    (root / "quality" / "cut.json").write_text('[{"period": "2026-09"')
    (root / "quality" / "odd.json").write_text('{"period": "2026-09"}')
    (root / "quality" / "row.json").write_text('[{"period": "2026-09"}]')
    (root / "ledger.json").write_text(json.dumps([{"ref": "ok", "status": "pass", "at": "2026-12-05"}]))
    table = {
        "dimensions": ["completeness"],
        "ledger": "ledger.json",
        "evidence": [{"id": "c1", "dimension": "completeness", "kind": "check", "ref": "ok"}],
        "deliveries": [{"period": "2026-09", "milestone": "published", "deadline": "2026-10-05"}],
        **({"milestones": milestones} if milestones else {}),
    }
    ctx = context(root, table)
    summary = panel().summary(ctx)
    assert summary.state == state
    assert summary.text.endswith(f"; 1 deliveries not measured: {why}")
    assert "late" not in summary.text
    deliveries = panel().grid(ctx, {})["deliveries"]
    assert (deliveries["milestones"], deliveries["unmeasured"]) == (milestones, why)
    [item] = deliveries["items"]
    assert (item["state"], item["delay_days"], item["uncaused"]) == ("unmeasured", 0, False)


@pytest.mark.parametrize("name", ["ledger.json", "quality/revisions.json"])
def test_a_ledger_that_cannot_be_parsed_is_named(tmp_path: Path, name: str) -> None:
    root = measured_project(tmp_path)
    (root / name).write_text("[")
    table = {
        "dimensions": ["traceability"], "ledger": "ledger.json", "revisions": "quality/revisions.json",
        "evidence": [{"id": "d1", "dimension": "traceability", "kind": "document", "ref": "docs/sla.md"}],
    }  # fmt: skip
    summary, grid = panel().summary(context(root, table)), panel().grid(context(root, table), {})
    assert summary.state == "unknown"
    said = {"ledger.json": "outcomes", "quality/revisions.json": "revision"}[name]
    assert f"the {said} ledger is not valid JSON" in summary.text
    assert name not in summary.text
    assert "is not valid JSON" in (grid["ledger_unread"] or grid["revisions"]["unread"])


def test_evidence_behind_a_ledger_that_cannot_be_parsed_is_unread_and_no_gap(tmp_path: Path) -> None:
    root = measured_project(tmp_path)
    (root / "ledger.json").write_text("[")
    table = {
        "dimensions": ["completeness", "traceability"], "ledger": "ledger.json",
        "deadlines": {"sales": "2020-01-01"},
        "evidence": [
            {"id": "c1", "dimension": "completeness", "kind": "check", "ref": "no_nulls", "dataset": "sales"},
            {"id": "d1", "dimension": "traceability", "kind": "document", "ref": "docs/sla.md"},
        ],
    }  # fmt: skip
    ctx = context(root, table)
    summary, grid = panel().summary(ctx), panel().grid(ctx, {})
    assert summary.state == "unknown"
    assert summary.text.startswith("at least 1 of 2 dimensions proven: 1 evidence not read, 0 uncovered; ")
    assert [d["state"] for d in grid["dimensions"]] == ["unread", "proven"]
    assert (grid["gaps"], grid["dimensions"][0]["evidence"][0]["overdue"]) == ([], False)
    with pytest.raises(Refused):  # nothing proves that there is a gap to close
        panel().gap_spec(ctx, {"evidence": "c1"})


def test_an_invalid_delivery_makes_the_panel_unavailable(tmp_path: Path) -> None:
    bad = measured(deliveries=[{"period": "p", "milestone": "m", "deadline": "soon"}])
    assert "deadline must be a YYYY-MM-DD" in (PANEL.available(context(project(tmp_path), bad)) or "")


@pytest.mark.parametrize(("zone", "now"), [BEHIND, AHEAD], ids=["behind", "ahead"])
def test_the_panel_judges_a_deadline_of_today_in_the_local_day(tmp_path: Path, zone: str, now: str) -> None:
    today = now[:10]
    table = declaration(
        deadlines={"sales": today},
        milestones="milestones.json",
        deliveries=[{"period": "p", "milestone": "published", "deadline": today}],
    )
    root = project(tmp_path)
    (root / "milestones.json").write_text("[]")
    with clock_at(tmp_path, zone, now):
        found = Quality().grid(context(root, table), {})
    assert found["dimensions"][0]["evidence"][0]["overdue"] is False
    assert [(d["state"], d["delay_days"]) for d in found["deliveries"]["items"]] == [("pending", 0)]


def test_unreadable_ledger_rows_are_said_by_the_summary_and_the_grid_without_their_content(tmp_path: Path) -> None:
    rows: list[Any] = [
        {"ref": "no_nulls", "status": "pass", "at": "2026-12-04"},
        {"ref": "no_nulls", "status": "fail", "at": "SECRET-date"},
        {"ref": "sales_fresh", "status": "pass", "at": "2026-12-04"},
        {"status": "SECRET-status"},
    ]
    ctx = context(project(tmp_path, rows))
    summary = panel().summary(ctx)
    grid = panel().grid(ctx, {})
    assert summary.state == "attention"  # traceability has no evidence
    assert (summary.partial, summary.waiting) == (True, 0)
    assert "; 2 rows of the outcomes ledger could not be read" in summary.text
    assert "1 evidence not read" in summary.text
    assert "0 evidence gaps" not in summary.text
    assert grid["ledger_rows_unread"] == 2
    assert [e["state"] for d in grid["dimensions"] for e in d["evidence"]] == ["unread", "proven", "proven"]
    for said in (summary.text, json.dumps(grid)):
        assert "SECRET" not in said
        assert str(tmp_path) not in said


def test_a_row_that_names_nothing_keeps_the_summary_from_ok(tmp_path: Path) -> None:
    table = declaration(dimensions=["completeness", "timeliness"])
    good = [{"ref": ref, "status": "pass", "at": "2026-12-04"} for ref in ("no_nulls", "sales_fresh")]
    ctx = context(project(tmp_path, [*good, {}]), table)
    summary = panel().summary(ctx)
    assert summary.partial
    assert (summary.state, summary.text) == (
        "unknown",
        "2 of 2 dimensions proven: 0 uncovered; 1 row of the outcomes ledger could not be read",
    )


def test_an_outcomes_ledger_that_cannot_be_read_counts_no_rows(tmp_path: Path) -> None:
    ctx = context(project(tmp_path))
    (tmp_path / "ledger.json").write_text("{")
    assert panel().grid(ctx, {})["ledger_rows_unread"] == 0
    summary = panel().summary(ctx)
    assert summary.partial
    assert "rows of the outcomes ledger" not in summary.text


def test_an_outcomes_ledger_read_whole_is_not_partial(tmp_path: Path) -> None:
    assert not panel().summary(context(project(tmp_path))).partial


BAD = {"ref": "no_nulls", "status": "fail", "at": "SECRET-date"}


@pytest.mark.parametrize(
    ("rows", "state", "cell"),
    [
        ([{"ref": "no_nulls", "status": "fail", "at": "2026-12-04"}, BAD], "critical", "failing"),
        (
            [{"ref": "no_nulls", "status": "fail", "at": "2026-12-01"}, {"ref": "no_nulls", "status": "pass",
             "at": "2026-12-04"}, BAD],
            "unknown",
            "unread",
        ),
        ([{"ref": "no_nulls", "status": "pass", "at": "2026-11-01"}, BAD], "unknown", "unread"),
        ([BAD], "unknown", "unread"),
    ],
    ids=["failure", "failure-then-pass", "stale-pass", "only-bad"],
)  # fmt: skip
def test_the_summary_for_a_requirement_with_an_unreadable_row(
    tmp_path: Path, rows: list[dict[str, Any]], state: str, cell: str
) -> None:
    evidence = {"id": "c1", "dimension": "completeness", "kind": "check", "ref": "no_nulls", "max_age_days": 2}
    ctx = context(project(tmp_path, rows), declaration(dimensions=["completeness"], evidence=[evidence]))
    summary = panel().summary(ctx)
    assert (summary.state, summary.partial) == (state, True)
    assert "1 row of the outcomes ledger could not be read" in summary.text
    assert ("at least 1 evidence gaps" in summary.text) == (cell == "failing")
    assert panel().grid(ctx, {})["dimensions"][0]["evidence"][0]["state"] == cell


def test_a_gap_spec_opens_for_a_failure_beside_an_unreadable_row(tmp_path: Path) -> None:
    root = project(tmp_path, [{"ref": "no_nulls", "status": "fail", "at": "2026-12-04"}, BAD])
    work = FakeWork()
    assert panel(work).gap_spec(context(root), {"evidence": "c1"})["ok"]
    assert "SECRET" not in repr(vars(work))
