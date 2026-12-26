"""The ``portfolio`` panel over a fake work source: portfolio rows, gantt bars, edges, undated specs, summary."""
# ruff: noqa: EM101 - the fake source fails with fixed messages

from __future__ import annotations

from dataclasses import replace
from datetime import date
from typing import TYPE_CHECKING, Any, cast

import pytest

from bricksmith.app.guards import Refused
from bricksmith.portal.panel import Partial, PortalContext, check
from bricksmith.portal.panels.portfolio import PANEL, Portfolio
from bricksmith.portal.registry import BUILTINS, Registry
from bricksmith.portal.work import (
    Deliveries,
    Delivery,
    Epic,
    EpicMember,
    Progress,
    Schedule,
    ScheduleNode,
    SpecSummary,
    WorkError,
)
from bricksmith.portal.work.health import Dates, health
from tests.fixtures.portal_clock import BEHIND, clock_at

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
    people_unread = ""

    def __init__(self, *, nodes: tuple[ScheduleNode, ...] = NODES) -> None:
        self.nodes = nodes
        self.found = Deliveries()

    def deliveries(self, since: str) -> Deliveries:  # noqa: ARG002
        return self.found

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


#: Before every date of ``NODES`` ends, so nothing in it is late unless a test moves the day.
TODAY = date(2026, 1, 15)


def panel_over(work: Any, today: date = TODAY) -> Portfolio:  # noqa: ANN401 - any source, or a fake of one
    return Portfolio(cast("Any", work), today=lambda: today)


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
        {
            "wave": 1,
            "title": "Screens",
            "done": 0,
            "building": 1,
            "open": 0,
            "blocked": 1,
            "unread": 0,
            "total": 2,
            "dropped": 0,
        },
        {
            "wave": 2,
            "title": "Wave 2",
            "done": 1,
            "building": 0,
            "open": 1,
            "blocked": 0,
            "unread": 0,
            "total": 2,
            "dropped": 0,
        },
    ]
    assert row["counts"] == {"done": 1, "building": 1, "open": 1, "blocked": 1, "unread": 0, "total": 4, "dropped": 0}
    assert row["health"] == {
        "key": "slipping",
        "tone": "critical",
        "label": "Slipping",
        "reason": "1 spec slipping, up to 4 days; 1 blocked",
    }
    assert data["figures"] == {
        "epics": 2,
        "unreadable": 1,
        "unread": 0,
        "past_target": 0,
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
    assert broken["error"] == "sp-broken"
    assert data["tags"] == ["portal", "ui"]


def test_the_tag_filter_keeps_epics_and_members_with_the_tag(portal_portfolio_ctx: PortalContext) -> None:
    rows = panel_over(FakeWork()).portfolio(portal_portfolio_ctx, {"tag": "ui"})["rows"]
    assert [r["id"] for r in rows] == ["10"]
    assert [m["label"] for m in rows[0]["at_risk"]] == ["S2"]
    assert rows[0]["waves"] == [
        {
            "wave": 1,
            "title": "Screens",
            "done": 0,
            "building": 0,
            "open": 0,
            "blocked": 1,
            "unread": 0,
            "total": 1,
            "dropped": 0,
        }
    ]
    assert panel_over(FakeWork()).portfolio(portal_portfolio_ctx, {"tag": "nope"})["rows"] == []


def test_gantt_bars_edges_critical_path_milestones_and_undated(
    portal_portfolio_ctx: PortalContext, tmp_path: Path
) -> None:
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
    assert data["today"] == "2026-01-15"
    with clock_at(tmp_path, *BEHIND):
        own_clock = Portfolio(cast("Any", FakeWork())).gantt(portal_portfolio_ctx, {})
    assert own_clock["today"] == "2026-12-24"  # the local day; the UTC one is the 25th
    assert data["reason"] is None
    assert [bars[i]["state"] for i in ("11", "12", "13")] == ["building", "blocked", "open"]
    (group,) = data["groups"]
    assert (group["id"], group["bars"], group["own"], group["target"]) == ("10", ["11", "12", "13"], False, None)
    assert group["counts"] == {"done": 1, "building": 1, "open": 1, "blocked": 1, "unread": 0, "total": 4, "dropped": 0}
    assert data["unreadable"] == ["20"]


def test_an_epic_with_nothing_blocked_or_slipping_is_on_track_only_when_it_has_dates(
    portal_portfolio_ctx: PortalContext,
) -> None:
    open_work = {"done": 0, "building": 1, "open": 1, "blocked": 0, "unread": 0, "total": 2, "dropped": 0}
    dates = Dates("2026-01-05", "2026-03-01")
    assert health(open_work, [], dates, TODAY)["key"] == "clear"
    assert health(open_work, [], replace(dates, target="2026-03-01"), TODAY)["key"] == "clear"
    assert health(open_work, [], Dates(target="2026-03-01"), TODAY)["key"] == "undated"
    late = replace(dates, target="2026-02-01")
    assert health({**open_work, "blocked": 1}, [], late, TODAY)["key"] == "blocked"
    assert health({**open_work, "done": 2}, [], late, TODAY)["key"] == "done"
    assert health({**open_work, "total": 0}, [], Dates(), TODAY)["key"] == "empty"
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
    assert empty["reason"] == "no open spec in this store"


class Calm(FakeWork):
    """One readable epic with four specs, one of them done and none blocked."""

    def __init__(self, nodes: tuple[ScheduleNode, ...], *, broken: bool = False, done: int = 1) -> None:
        super().__init__(nodes=nodes)
        self.broken, self.done = broken, done

    def epics(self) -> list[SpecSummary]:
        return [s for s in super().epics() if self.broken or s.id == "10"]

    def epic(self, spec_id: str) -> Epic:
        found = super().epic(spec_id)
        members = tuple(
            EpicMember(f"S{n}", f"Bed {n}", spec=f"1{n}", group=1, status="done" if n <= self.done else "open")
            for n in range(1, 5)
        )
        return replace(found, members=members)


def _garden(target: str | None, *ends: str | None, own_end: str | None = None) -> tuple[ScheduleNode, ...]:
    specs = (ScheduleNode(f"1{n}", start="2025-01-02" if end else None, end=end) for n, end in enumerate(ends, 1))
    return (ScheduleNode("10", target=target, end=own_end), *specs)


def test_an_open_epic_past_its_date_is_late_and_says_which_date(portal_portfolio_ctx: PortalContext) -> None:
    def verdict(nodes: tuple[ScheduleNode, ...], today: date) -> tuple[str, str, str]:
        row = panel_over(Calm(nodes), today).portfolio(portal_portfolio_ctx, {})["rows"][0]
        return row["health"]["key"], row["health"]["label"], row["health"]["reason"]

    ends = ("2025-01-20", "2025-02-10", "2025-02-10", "2025-02-10")
    after = date(2025, 3, 3)
    target = _garden("2025-02-28", *ends)
    assert verdict(target, after) == ("late", "Past target", "the target 2025-02-28 has passed")
    assert verdict(target, date(2025, 2, 10))[:2] == ("clear", "On track")  # its last day is not behind it
    alone = _garden(None, *ends)
    assert verdict(alone, after) == ("late", "Late", "the last date of its specs 2025-02-10 has passed")
    own = _garden(None, None, None, None, "2025-06-01", own_end="2025-02-20")
    assert verdict(own, after) == ("late", "Late", "the end of the epic 2025-02-20 has passed")
    done = panel_over(Calm(target, done=4), after).portfolio(portal_portfolio_ctx, {})["rows"][0]
    assert (done["health"]["key"], done["past_target"]) == ("done", False)


def test_the_gantt_gives_an_epic_the_word_of_its_portfolio_row(portal_portfolio_ctx: PortalContext) -> None:
    nodes = _garden("2025-02-28", "2025-02-10", "2025-02-10")
    panel = panel_over(Calm(nodes), date(2025, 3, 3))
    (row,), (group,) = (
        panel.portfolio(portal_portfolio_ctx, {})["rows"],
        panel.gantt(portal_portfolio_ctx, {})["groups"],
    )
    assert group["health"] == row["health"]
    assert group["health"]["label"] == "Past target"


def test_a_spec_left_without_a_date_is_counted_beside_on_track(portal_portfolio_ctx: PortalContext) -> None:
    nodes = _garden("2025-02-28", "2025-02-10", "2025-02-10", None, None)
    panel = panel_over(Calm(nodes), date(2025, 1, 15))
    verdict = panel.portfolio(portal_portfolio_ctx, {})["rows"][0]["health"]
    assert (verdict["key"], verdict["reason"]) == ("clear", "nothing blocked, late or slipping; 2 specs without a date")
    assert [u["id"] for u in panel.gantt(portal_portfolio_ctx, {})["undated"]] == ["13", "14"]


def test_past_target_counts_an_epic_that_reads_blocked_slipping_or_done(portal_portfolio_ctx: PortalContext) -> None:
    nodes = _garden("2025-02-28", "2025-02-10", "2025-03-20")
    slipping = tuple(replace(n, slip_days=20) if n.id == "12" else n for n in nodes)

    class Stuck(Calm):
        def epic(self, spec_id: str) -> Epic:
            found = super().epic(spec_id)
            return replace(found, members=(*found.members[:3], replace(found.members[3], stage="blocked")))

    def read(work: Calm) -> tuple[str, str, str, str]:
        panel = panel_over(work, date(2025, 3, 3))
        verdict, summary = (
            panel.portfolio(portal_portfolio_ctx, {})["rows"][0]["health"],
            panel.summary(portal_portfolio_ctx),
        )
        return verdict["key"], verdict["reason"], summary.state, summary.text

    passed = "the target 2025-02-28 has passed"
    assert read(Stuck(nodes)) == (
        "blocked", f"1 of 4 specs blocked; {passed}", "attention", "1 epics · 1 spec at risk · 1 past target",
    )  # fmt: skip
    assert read(Calm(slipping)) == (
        "slipping", f"1 spec slipping, up to 20 days; {passed}", "attention",
        "1 epics · 1 spec at risk · 1 past target",
    )  # fmt: skip
    assert read(Calm(nodes, done=4)) == (
        "done", "every spec is done; specs end 2025-03-20, after the target 2025-02-28", "ok",
        "1 epics · 0 specs at risk · 1 past target",
    )  # fmt: skip


def test_an_epic_that_could_not_be_read_leaves_the_portfolio_unknown(portal_portfolio_ctx: PortalContext) -> None:
    calm = _garden("2026-03-31", "2026-02-10", "2026-02-10", "2026-02-10", "2026-02-10")
    summary = panel_over(Calm(calm, broken=True)).summary(portal_portfolio_ctx)
    assert (summary.state, summary.text) == ("unknown", "2 epics · 1 could not be read")
    assert panel_over(Calm(calm)).summary(portal_portfolio_ctx).state == "ok"
    late = panel_over(Calm(calm, broken=True), date(2026, 4, 1)).summary(portal_portfolio_ctx)
    assert (late.state, late.text) == ("attention", "2 epics · at least 1 past target · 1 could not be read")
    tagged = panel_over(Calm(calm, broken=True)).portfolio(portal_portfolio_ctx, {"tag": "ui"})
    assert ([r["id"] for r in tagged["rows"]], tagged["figures"]["unreadable"]) == (["10"], 1)
    for work, partial in ((Calm(calm, broken=True), True), (Calm(calm), False)):  # the cache keeps only a whole answer
        panel = panel_over(work)
        answers = (panel.portfolio(portal_portfolio_ctx, {}), panel.gantt(portal_portfolio_ctx, {}))
        assert [isinstance(a, Partial) for a in answers] == [partial, partial]


class Unseen(Calm):
    """The store with one member whose state the launcher could not look up."""

    def epic(self, spec_id: str) -> Epic:
        found = super().epic(spec_id)
        return replace(found, members=(*found.members[:3], replace(found.members[3], status="missing")))


class Undated(Calm):
    """The store when the schedule does not answer."""

    def schedule(self) -> Schedule:
        return Schedule(unread="dates could not be read")


def test_a_count_over_a_part_of_the_portfolio_is_a_floor_for_the_bell(portal_portfolio_ctx: PortalContext) -> None:
    calm = _garden("2026-03-31", "2026-02-10", "2026-02-10", "2026-02-10", "2026-02-10")
    for work in (Calm(calm, broken=True), Unseen(calm), Undated(calm)):
        summary = panel_over(work).summary(portal_portfolio_ctx)
        found = (summary.state, summary.waiting, summary.partial, summary.unset)
        assert found == ("unknown", 0, True, False), type(work).__name__
    whole = panel_over(Calm(calm)).summary(portal_portfolio_ctx)
    assert (whole.state, whole.partial, whole.unset) == ("ok", False, False)


def test_summary_counts_members_at_risk(portal_portfolio_ctx: PortalContext) -> None:
    summary = panel_over(FakeWork()).summary(portal_portfolio_ctx)
    assert (summary.state, summary.waiting) == ("attention", 1)
    assert summary.text == "2 epics · at least 1 spec at risk · 1 could not be read"


def test_an_epic_whose_own_end_is_after_its_target_is_past_target(portal_portfolio_ctx: PortalContext) -> None:
    class OneOpen(FakeWork):
        def epic(self, spec_id: str) -> Epic:
            found = super().epic(spec_id)
            return replace(
                found, members=(EpicMember("S1", "Board", spec="11", group=1, status="open", stage="ready"),)
            )

    def verdict(*nodes: ScheduleNode) -> dict[str, str]:
        return panel_over(OneOpen(nodes=nodes)).portfolio(portal_portfolio_ctx, {})["rows"][0]["health"]

    epic = ScheduleNode("10", target="2026-02-15", end="2026-03-10", title="Portal epic")
    member = ScheduleNode("11", start="2026-01-05", end="2026-02-10", title="Board")
    own = verdict(epic, member)
    assert (own["key"], own["label"]) == ("late", "Past target")
    assert own["reason"] == "the epic ends 2026-03-10, after the target 2026-02-15"
    assert verdict(epic)["key"] == "late"  # no member has a date
    late_member = verdict(epic, replace(member, end="2026-03-20"))
    assert late_member["reason"] == "specs end 2026-03-20, after the target 2026-02-15"
    assert verdict(replace(epic, end="2026-02-15"), member)["key"] == "clear"
    summary = panel_over(OneOpen(nodes=(epic, member))).summary(portal_portfolio_ctx)
    assert summary.text == "2 epics · at least 1 past target · 1 could not be read"


def test_availability_reports_a_project_without_a_store(
    portal_portfolio_ctx: PortalContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("QUENCHING_CQ", raising=False)
    # A basetemp inside a checkout must not let git walk up to that checkout's own store branch.
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(portal_portfolio_ctx.project.parent))
    assert panel_over(FakeWork()).available(portal_portfolio_ctx) is None
    assert "no quenching launcher" in (Portfolio().available(portal_portfolio_ctx) or "")


def _delivered(*days: int, **kw: Any) -> Deliveries:  # noqa: ANN401 - the other fields of the answer
    items = tuple(
        Delivery(str(n), f"2026-01-{10 + d:02d}", "2026-01-10", ("ui",) if n else ()) for n, d in enumerate(days)
    )
    return Deliveries(items, **kw)


def _figures_of(found: Deliveries, ctx: PortalContext, **query: str) -> dict[str, Any]:
    work = FakeWork()
    work.found = found
    return panel_over(work).deliveries(ctx, query)


def test_the_median_needs_five_deliveries_with_both_dates(portal_portfolio_ctx: PortalContext) -> None:
    five = _figures_of(_delivered(1, 2, 3, 4, 5), portal_portfolio_ctx)
    assert (five["count"], five["dated"], five["median_days"], five["since"]) == (5, 5, 3, "2025-12-17")
    assert not isinstance(five, Partial)
    four = _figures_of(_delivered(1, 2, 3, 4), portal_portfolio_ctx)
    assert (four["count"], four["median_days"]) == (4, None)
    undated = replace(_delivered(1, 2, 3, 4, 5), items=(*_delivered(1, 2, 3, 4).items, Delivery("9", "2026-01-12")))
    found = _figures_of(undated, portal_portfolio_ctx)
    assert (found["count"], found["dated"], found["median_days"]) == (5, 4, None)
    assert _figures_of(_delivered(1, 2, 3, 4, 5), portal_portfolio_ctx, tag="ui")["count"] == 4
    empty = _figures_of(Deliveries(), portal_portfolio_ctx)
    assert (empty["count"], empty["median_days"], empty["partial"], empty["unread"]) == (0, None, [], "")


def test_a_cut_or_untold_read_of_the_deliveries_is_partial(portal_portfolio_ctx: PortalContext) -> None:
    cut = _figures_of(_delivered(1, cut=True, untold=2, skipped=1), portal_portfolio_ctx)
    assert isinstance(cut, Partial)
    assert cut["partial"] == [
        "the activity read was cut",
        "2 specs archived without a readable outcome or day",
        "1 stored lines could not be read as events",
    ]


def test_a_failed_read_of_the_deliveries_is_refused_and_leaves_the_rows(portal_portfolio_ctx: PortalContext) -> None:
    class NoFeed(FakeWork):
        def deliveries(self, since: str) -> Deliveries:  # noqa: ARG002
            raise WorkError("sp-git-fetch", "the store did not answer")

    panel = panel_over(NoFeed())
    with pytest.raises(Refused) as failed:
        panel.deliveries(portal_portfolio_ctx, {})
    assert str(failed.value) == "the specs could not be read (sp-git-fetch)"
    assert panel.portfolio(portal_portfolio_ctx, {})["rows"]
    assert panel.summary(portal_portfolio_ctx).state == "attention"  # the tray reads no deliveries


def test_a_row_carries_owner_team_quarter_and_the_next_step(portal_portfolio_ctx: PortalContext) -> None:
    class Owned(FakeWork):
        def epic(self, spec_id: str) -> Epic:
            found = super().epic(spec_id)
            return replace(found, summary=replace(found.summary, owner="ana", team="orchard"))

    nodes = (*NODES, ScheduleNode("10", target="2026-04-01", title="Portal epic"))
    row, broken = panel_over(Owned(nodes=nodes)).portfolio(portal_portfolio_ctx, {})["rows"]
    assert (row["owner"], row["team"], row["quarter"]) == ("ana", "orchard", "Q2 2026")
    assert (row["next"], row["all_waiting"]) == ({"label": "S1", "title": "Board", "spec": "11"}, False)
    assert (broken["owner"], broken["team"], broken["quarter"], broken["next"]) == (None, None, None, None)
    tagged = panel_over(Owned()).portfolio(portal_portfolio_ctx, {"tag": "ui"})["rows"][0]
    assert tagged["next"]["label"] == "S1"  # the epic's next step, though the row shows only the tagged members
    bare = panel_over(FakeWork()).portfolio(portal_portfolio_ctx, {})["rows"][0]
    assert (bare["owner"], bare["team"], bare["quarter"]) == (None, None, None)


def test_an_epic_whose_open_specs_all_wait_has_no_next_step(portal_portfolio_ctx: PortalContext) -> None:
    class Held(FakeWork):
        def epic(self, spec_id: str) -> Epic:
            found = super().epic(spec_id)
            return replace(found, members=tuple(replace(m, waiting_on=("S0",)) for m in found.members))

    row = panel_over(Held()).portfolio(portal_portfolio_ctx, {})["rows"][0]
    assert (row["next"], row["all_waiting"]) == (None, True)
    done = panel_over(Calm(NODES, done=4)).portfolio(portal_portfolio_ctx, {})["rows"][0]
    assert (done["next"], done["all_waiting"]) == (None, False)


@pytest.mark.parametrize(
    ("unread", "unchecked", "floor"), [(0, 0, ""), (1, 0, "at least "), (0, 1, "at least "), (1, 1, "at least ")]
)
def test_a_blocked_count_in_the_reason_is_a_floor_when_a_member_was_not_read(
    unread: int, unchecked: int, floor: str
) -> None:
    counts = {"done": 0, "building": 1, "open": 1, "blocked": 1, "unread": unread, "total": 4, "dropped": 0}
    counts |= {"unchecked": unchecked} if unchecked else {}
    dates = Dates("2026-01-05", "2026-03-01")
    assert health(counts, [], dates, TODAY)["reason"] == f"{floor}1 of 4 specs blocked"
    slipping = "at least " if unread else ""  # unread tasks change no date
    assert health(counts, [3], dates, TODAY)["reason"] == f"{slipping}1 spec slipping, up to 3 days; {floor}1 blocked"


def test_the_epic_verdict_decides_a_bar_before_the_archive_does(portal_portfolio_ctx: PortalContext) -> None:
    nodes = tuple(
        ScheduleNode(str(n), start="2026-01-05", end="2026-01-20", phase="archive", title=f"Bed {n}")
        for n in (11, 12, 13, 14)
    )

    class Archived(FakeWork):
        def epic(self, spec_id: str) -> Epic:
            found = super().epic(spec_id)
            members = (
                EpicMember("S1", "Unmerged", spec="11", status="unmerged", stage="archive"),
                EpicMember("S2", "Given up", spec="12", status="dropped", stage="archive"),
                EpicMember("S3", "Shipped", spec="13", status="done", stage="archive"),
            )  # spec 14 is judged by no epic
            return replace(found, members=members)

    data = panel_over(Archived(nodes=nodes)).gantt(portal_portfolio_ctx, {})
    assert {b["id"]: b["state"] for b in data["bars"]} == {
        "11": "unmerged",
        "12": "dropped",
        "13": "done",
        "14": "done",
    }
    (group,) = data["groups"]
    assert (group["counts"]["done"], group["counts"]["unmerged"], group["counts"]["dropped"]) == (1, 1, 1)


def test_a_slipping_count_is_a_floor_when_a_spec_was_not_read() -> None:
    counts = {"done": 0, "building": 1, "open": 1, "blocked": 1, "unread": 1, "total": 4, "dropped": 0}
    reason = health(counts, [3], Dates("2026-01-05", "2026-03-01"), TODAY)["reason"]
    assert reason.startswith("at least 1 spec slipping, up to 3 days; ")


def test_an_unmerged_member_has_its_own_word_on_its_bar_and_in_the_counts(
    portal_portfolio_ctx: PortalContext,
) -> None:
    nodes = (ScheduleNode("11", start="2026-01-05", end="2026-01-20", phase="archive", title="Board"),)

    class Waiting(FakeWork):
        def epic(self, spec_id: str) -> Epic:
            found = super().epic(spec_id)
            member = EpicMember("S1", "Board", spec="11", group=1, status="unmerged", stage="archive",
                                waiting_on=("S0",))  # fmt: skip
            return replace(found, members=(member,))

    panel = panel_over(Waiting(nodes=nodes))
    data = panel.gantt(portal_portfolio_ctx, {})
    assert [b["state"] for b in data["bars"]] == ["unmerged"]
    row = panel.portfolio(portal_portfolio_ctx, {})["rows"][0]
    for counts in (data["groups"][0]["counts"], row["counts"], row["waves"][0]):
        assert (counts["unmerged"], counts["done"], counts["open"], counts["blocked"]) == (1, 0, 0, 0)
    assert row["mix"] == {"not merged": 1}
    assert row["at_risk"] == []
    assert row["next"] is None  # it still waits for S0


def test_a_gantt_whose_only_gap_is_an_unmerged_member_s_tasks_is_partial(portal_portfolio_ctx: PortalContext) -> None:
    class Gap(FakeWork):
        reason = ""

        def epic(self, spec_id: str) -> Epic:
            found = super().epic(spec_id)
            member = EpicMember(
                "S4", "Shipped", spec="14", status="unmerged", stage="archive", tasks_unread=self.reason
            )
            return replace(found, members=(member,))

    nodes = (ScheduleNode("14", start="2026-01-05", end="2026-01-20", phase="archive", title="Done thing"),)
    work = Gap(nodes=nodes)
    assert not isinstance(panel_over(work).gantt(portal_portfolio_ctx, {"epic": "10"}), Partial)
    work.reason = "work-timeout: launcher exceeded 30s"
    gantt = panel_over(work).gantt(portal_portfolio_ctx, {"epic": "10"})
    assert isinstance(gantt, Partial)  # asked again, not kept as whole
    assert gantt["tasks_unread"] == work.reason
