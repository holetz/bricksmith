"""The ``portfolio`` panel over a fake work source: portfolio rows, gantt bars, edges, undated specs, summary."""
# ruff: noqa: EM101 - the fake source fails with fixed messages

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, cast

import pytest

from bricksmith.app.guards import Refused
from bricksmith.portal.panel import PortalContext, check
from bricksmith.portal.panels.portfolio import PANEL, Portfolio, _health
from bricksmith.portal.registry import BUILTINS, Registry
from bricksmith.portal.work import (
    Epic,
    EpicMember,
    GitStoreSource,
    Progress,
    Schedule,
    ScheduleNode,
    SpecSummary,
    WorkError,
)

if TYPE_CHECKING:
    from pathlib import Path


def _specs() -> list[SpecSummary]:
    return [
        SpecSummary("10", "Portal epic", stage="executing", is_epic=True),
        SpecSummary("11", "Board", stage="executing", tags=("portal",)),
        SpecSummary("12", "Spec view", stage="ready", tags=("portal", "ui")),
        SpecSummary("13", "Epic view", stage="ready"),
        SpecSummary("14", "Done thing", stage="archive"),
        SpecSummary("20", "Data epic", stage="designed", is_epic=True),
    ]


NODES = (
    ScheduleNode("11", start="2026-01-05", end="2026-01-20", critical=True, title="Board"),
    ScheduleNode("12", start="2026-01-10", target="2026-02-01", title="Spec view", depends_on=("11",), slip_days=4),
    ScheduleNode("13", target="2026-03-01", title="Epic view", depends_on=("12", "99"), critical=True),
    ScheduleNode("14", title="Done thing", phase="archive"),
    ScheduleNode("15", title="Loose end"),
    ScheduleNode("16", title="Bad date", start="not-a-date"),
)


class FakeWork:
    def __init__(self, *, nodes: tuple[ScheduleNode, ...] = NODES) -> None:
        self.nodes = nodes

    def specs(self) -> list[SpecSummary]:
        return _specs()

    def epics(self) -> list[SpecSummary]:
        return [s for s in _specs() if s.is_epic]

    def epic(self, spec_id: str) -> Epic:
        if spec_id == "20":
            raise WorkError("sp-broken", "cannot read the data epic")
        if spec_id != "10":
            raise WorkError("work-not-epic", f"spec {spec_id} lists no members")
        members = (
            EpicMember("S1", "Board", spec="11", group=1, status="open", stage="executing"),
            EpicMember("S2", "Spec view", spec="12", group=1, status="open", stage="blocked", waiting_on=("S1",)),
            EpicMember("S3", "Epic view", spec="13", group=2, status="open", stage="ready", after=("S1",)),
            EpicMember("S4", "Shipped", spec="14", group=2, status="done", stage="archive"),
        )
        return Epic(
            summary=_specs()[0],
            groups=("Screens",),
            members=members,
            progress=Progress(done=1, total=4, blocked=1),
        )

    def schedule(self) -> Schedule:
        return Schedule(nodes=self.nodes, critical_path=("11", "13"))

    def __getattr__(self, name: str) -> Any:  # noqa: ANN401 - the panel never calls the rest
        raise AssertionError(name)


def panel_over(work: FakeWork) -> Portfolio:
    return Portfolio(cast("Any", work))


@pytest.fixture
def portal_portfolio_ctx(tmp_path: Path) -> PortalContext:
    return PortalContext(tmp_path, None)  # type: ignore[arg-type]


def test_the_panel_is_registered_and_obeys_the_contract() -> None:
    assert "bricksmith.portal.panels.portfolio" in BUILTINS
    assert check(PANEL) is None
    assert (PANEL.section, PANEL.screen.name) == ("work", "portfolio.js")  # type: ignore[union-attr]
    assert "portfolio" in [p.id for p in Registry.load(plugins=[]).panels]


def test_portfolio_rows_carry_wave_progress_mix_risk_and_dates(portal_portfolio_ctx: PortalContext) -> None:
    data = panel_over(FakeWork()).portfolio(portal_portfolio_ctx, {})
    row, broken = data["rows"]
    assert row["id"] == "10"
    assert row["waves"] == [
        {"wave": 1, "title": "Screens", "done": 0, "building": 1, "open": 0, "blocked": 1, "total": 2},
        {"wave": 2, "title": "Wave 2", "done": 1, "building": 0, "open": 1, "blocked": 0, "total": 2},
    ]
    assert row["counts"] == {"done": 1, "building": 1, "open": 1, "blocked": 1, "total": 4}
    assert row["health"] == {
        "key": "slipping",
        "tone": "critical",
        "label": "Slipping",
        "reason": "1 spec slipping, up to 4 days; 1 blocked",
    }
    assert data["figures"] == {
        "epics": 2,
        "unreadable": 1,
        "total": 4,
        "done": 1,
        "blocked": 1,
        "slipping": 1,
        "at_risk": 1,
    }
    assert broken["health"]["key"] == "unreadable"
    assert row["mix"] == {"executing": 1, "blocked": 1, "ready": 1, "archive": 1}
    reasons = {r["spec"]: r["reason"] for r in row["at_risk"]}
    assert reasons == {"12": "blocked on S1; slipping 4 days"}
    assert row["dates"] == {"start": "2026-01-05", "end": "2026-03-01"}
    assert (broken["id"], broken["waves"], broken["dates"]) == ("20", [], None)
    assert "cannot read the data epic" in broken["error"]
    assert data["tags"] == ["portal", "ui"]


def test_the_tag_filter_keeps_epics_and_members_with_the_tag(portal_portfolio_ctx: PortalContext) -> None:
    rows = panel_over(FakeWork()).portfolio(portal_portfolio_ctx, {"tag": "ui"})["rows"]
    assert [r["id"] for r in rows] == ["10"]
    assert [m["label"] for m in rows[0]["at_risk"]] == ["S2"]
    assert rows[0]["waves"] == [
        {"wave": 1, "title": "Screens", "done": 0, "building": 0, "open": 0, "blocked": 1, "total": 1}
    ]
    assert panel_over(FakeWork()).portfolio(portal_portfolio_ctx, {"tag": "nope"})["rows"] == []


def test_gantt_bars_edges_critical_path_milestones_and_undated(portal_portfolio_ctx: PortalContext) -> None:
    data = panel_over(FakeWork()).gantt(portal_portfolio_ctx, {})
    bars = {b["id"]: b for b in data["bars"]}
    assert set(bars) == {"11", "12", "13"}
    assert (bars["11"]["start"], bars["11"]["end"], bars["11"]["milestone"]) == ("2026-01-05", "2026-01-20", False)
    assert (bars["12"]["start"], bars["12"]["end"]) == ("2026-01-10", "2026-02-01")
    assert (bars["13"]["start"], bars["13"]["end"], bars["13"]["milestone"]) == ("2026-03-01", "2026-03-01", True)
    assert [bars[i]["critical"] for i in ("11", "12", "13")] == [True, False, True]
    assert bars["12"]["slip_days"] == 4
    assert data["edges"] == [{"from": "11", "to": "12"}, {"from": "12", "to": "13"}]
    assert bars["13"]["depends_on"] == ["12"]
    assert [u["id"] for u in data["undated"]] == ["15", "16"]
    assert data["critical_path"] == ["11", "13"]
    assert data["zoom"] == "week"
    assert data["today"] == datetime.now(UTC).date().isoformat()
    assert data["reason"] is None
    assert [bars[i]["state"] for i in ("11", "12", "13")] == ["building", "blocked", "open"]
    (group,) = data["groups"]
    assert (group["id"], group["bars"], group["own"], group["target"]) == ("10", ["11", "12", "13"], False, None)
    assert group["counts"] == {"done": 1, "building": 1, "open": 1, "blocked": 1, "total": 4}
    assert data["unreadable"] == ["20"]


def test_an_epic_with_nothing_blocked_or_slipping_is_on_track_only_when_it_has_dates(
    portal_portfolio_ctx: PortalContext,
) -> None:
    open_work = {"done": 0, "building": 1, "open": 1, "blocked": 0, "total": 2}
    dates = {"start": "2026-01-05", "end": "2026-03-01"}
    assert _health(open_work, [], dates, None)["key"] == "clear"
    assert _health(open_work, [], dates, "2026-03-01")["key"] == "clear"
    assert _health(open_work, [], None, "2026-03-01")["key"] == "undated"
    assert _health({**open_work, "blocked": 1}, [], dates, "2026-02-01")["key"] == "blocked"
    assert _health({**open_work, "done": 2}, [], dates, "2026-02-01")["key"] == "done"
    assert _health({**open_work, "total": 0}, [], None, None)["key"] == "empty"
    assert portal_portfolio_ctx.project


def test_an_epic_drawn_through_its_specs_is_not_listed_as_undated(portal_portfolio_ctx: PortalContext) -> None:
    nodes = (*NODES, ScheduleNode("10", title="Portal epic"))
    data = panel_over(FakeWork(nodes=nodes)).gantt(portal_portfolio_ctx, {})
    assert [u["id"] for u in data["undated"]] == ["15", "16"]


def test_an_epic_that_ends_after_its_target_is_not_on_track(portal_portfolio_ctx: PortalContext) -> None:
    nodes = (
        ScheduleNode("10", target="2026-02-15", title="Portal epic"),
        ScheduleNode("11", start="2026-01-05", end="2026-03-01", title="Board"),
    )

    class OpenWork(FakeWork):
        def epic(self, spec_id: str) -> Epic:  # noqa: ARG002
            member = EpicMember("S1", "Board", spec="11", group=1, status="open", stage="executing")
            return Epic(summary=_specs()[0], members=(member,), progress=Progress(total=1))

    row = panel_over(OpenWork(nodes=nodes)).portfolio(portal_portfolio_ctx, {})["rows"][0]
    assert (row["target"], row["dates"]["end"]) == ("2026-02-15", "2026-03-01")
    assert row["health"] == {
        "key": "late",
        "tone": "attention",
        "label": "Past target",
        "reason": "specs end 2026-03-01, after the target 2026-02-15",
    }


def test_gantt_narrows_by_epic_and_tag_and_validates_zoom(portal_portfolio_ctx: PortalContext) -> None:
    panel = panel_over(FakeWork())
    assert {b["id"] for b in panel.gantt(portal_portfolio_ctx, {"epic": "#10"})["bars"]} == {"11", "12", "13"}
    assert {b["id"] for b in panel.gantt(portal_portfolio_ctx, {"tag": "ui"})["bars"]} == {"12"}
    assert panel.gantt(portal_portfolio_ctx, {"tag": "ui"})["edges"] == []
    assert panel.gantt(portal_portfolio_ctx, {"zoom": "month"})["zoom"] == "month"
    with pytest.raises(Refused) as bad:
        panel.gantt(portal_portfolio_ctx, {"zoom": "year"})
    assert bad.value.status == 422
    with pytest.raises(Refused) as missing:
        panel.gantt(portal_portfolio_ctx, {"epic": "13"})
    assert "work-not-epic" in str(missing.value)


def test_a_schedule_without_dates_says_why_and_lists_everything_apart(portal_portfolio_ctx: PortalContext) -> None:
    undated = (ScheduleNode("11", title="Board"), ScheduleNode("12", title="Spec view"))
    data = panel_over(FakeWork(nodes=undated)).gantt(portal_portfolio_ctx, {})
    assert data["bars"] == []
    assert [u["id"] for u in data["undated"]] == ["11", "12"]
    assert "start, target or end date" in data["reason"]
    empty = panel_over(FakeWork(nodes=())).gantt(portal_portfolio_ctx, {})
    assert "derives no schedule" in empty["reason"]


def test_the_git_store_fallback_has_no_dates(tmp_path: Path) -> None:
    assert GitStoreSource.schedule(None).nodes == ()  # type: ignore[arg-type]
    assert tmp_path


def test_summary_counts_members_at_risk(portal_portfolio_ctx: PortalContext) -> None:
    summary = panel_over(FakeWork()).summary(portal_portfolio_ctx)
    assert (summary.state, summary.waiting) == ("attention", 1)
    assert summary.text == "2 epics · 1 spec at risk · 1 could not be read"


def test_an_epic_whose_own_end_is_after_its_target_is_past_target(portal_portfolio_ctx: PortalContext) -> None:
    class Calm(FakeWork):
        def epic(self, spec_id: str) -> Epic:
            found = super().epic(spec_id)
            return replace(
                found, members=(EpicMember("S1", "Board", spec="11", group=1, status="open", stage="ready"),)
            )

    def health(*nodes: ScheduleNode) -> dict[str, str]:
        return panel_over(Calm(nodes=nodes)).portfolio(portal_portfolio_ctx, {})["rows"][0]["health"]

    epic = ScheduleNode("10", target="2026-02-15", end="2026-03-10", title="Portal epic")
    member = ScheduleNode("11", start="2026-01-05", end="2026-02-10", title="Board")
    own = health(epic, member)
    assert (own["key"], own["label"]) == ("late", "Past target")
    assert own["reason"] == "the epic ends 2026-03-10, after the target 2026-02-15"
    assert health(epic)["key"] == "late"  # no member has a date
    late_member = health(epic, replace(member, end="2026-03-20"))
    assert late_member["reason"] == "specs end 2026-03-20, after the target 2026-02-15"
    assert health(replace(epic, end="2026-02-15"), member)["key"] == "clear"
    summary = panel_over(Calm(nodes=(epic, member))).summary(portal_portfolio_ctx)
    assert summary.text == "2 epics · 0 specs at risk · 1 past target · 1 could not be read"


def test_availability_reports_a_project_without_a_store(
    portal_portfolio_ctx: PortalContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("QUENCHING_CQ", raising=False)
    # A basetemp inside a checkout must not let git walk up to that checkout's own store branch.
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(portal_portfolio_ctx.project.parent))
    assert panel_over(FakeWork()).available(portal_portfolio_ctx) is None
    assert "no quenching launcher" in (Portfolio().available(portal_portfolio_ctx) or "")
