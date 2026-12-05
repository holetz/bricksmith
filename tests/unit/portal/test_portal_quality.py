"""The ``quality`` panel over synthetic declarations: grid, summary, unavailable reasons and the gap-spec write."""

from __future__ import annotations

import datetime as dt
import json
from dataclasses import replace
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.app.guards import Refused
from bricksmith.portal.config import PortalConfig
from bricksmith.portal.panel import PortalContext, check
from bricksmith.portal.panels.quality import PANEL, Quality
from bricksmith.portal.registry import BUILTINS, Registry
from bricksmith.portal.work import WorkConflictError, WorkError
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
