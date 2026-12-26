"""The portfolio and Gantt screens in Chromium, offline over a fake schedule."""

from __future__ import annotations

import os
import re
import socket
import threading
from dataclasses import replace
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import pytest
import uvicorn
from playwright.sync_api import Route, expect

from bricksmith.portal.config import PortalConfig
from bricksmith.portal.panels.portfolio import Portfolio
from bricksmith.portal.registry import Registry
from bricksmith.portal.server import create_portal
from bricksmith.portal.session import Session
from bricksmith.portal.work import Deliveries, Delivery, Epic, GitStoreSource, ScheduleNode, SpecSummary, WorkError
from tests.fixtures.portal_browser import Page, new_context
from tests.fixtures.portal_clock import BEHIND, clock_at
from tests.unit.portal.browser.a11y import violations
from tests.unit.portal.browser.harness import TOKEN, Harness
from tests.unit.portal.test_portal_portfolio import NODES, Calm, FakeWork, _garden
from tests.unit.portal.work.test_health import GARDEN

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator


class Point:
    name = "portfolio"

    def __init__(self, panel: Portfolio) -> None:
        self.panel = panel

    def load(self) -> Portfolio:
        return self.panel


class PortfolioHarness(Harness):
    """The portal with only the portfolio panel, over an in-memory work source."""

    def __init__(self, root: Path, work: Any = None, today: date | None = None) -> None:  # noqa: ANN401
        project = root / "demo-project"
        project.mkdir()
        panel = Portfolio(cast("Any", work or FakeWork()), today=(lambda: today) if today else None)
        registry = Registry.load(builtins=(), plugins=[Point(panel)])  # type: ignore[arg-type]
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self.port = probe.getsockname()[1]
        self.url = f"http://127.0.0.1:{self.port}"
        self.session = Session(TOKEN)
        hosts = (f"127.0.0.1:{self.port}", f"localhost:{self.port}")
        self.app = create_portal(
            registry, project=project, config=PortalConfig(refresh_seconds=600), allowed_hosts=hosts,
            session=self.session, read_only=True,
        )  # fmt: skip
        self.server = uvicorn.Server(uvicorn.Config(self.app, host="127.0.0.1", port=self.port, log_level="error"))
        self._thread = threading.Thread(target=self.server.run, daemon=True)


PORTAL_FIXTURE = "portfolio_portal"  # the portal the shared ``page`` fixture signs in to


@pytest.fixture
def portfolio_portal(tmp_path: Path) -> Iterator[PortfolioHarness]:
    started = PortfolioHarness(tmp_path).start()
    yield started  # type: ignore[misc]
    started.stop()


def test_the_portfolio_counts_specs_and_a_row_opens_its_waves_and_risk(page: Page) -> None:
    page.sign_in("#/portfolio")
    page.page.wait_for_selector("[data-test=portfolio-view] [data-epic='10']")
    figures = page.page.locator("[data-test=pf-figures]")
    expect(figures).to_contain_text("1 of 4", use_inner_text=True)
    expect(figures).to_contain_text("1 blocked · at least 1 slipping", use_inner_text=True)
    row = page.page.locator("[data-epic='10']")
    expect(row.locator("[data-test=epic-progress]")).to_have_text("1/4 done · 1 blocked", use_inner_text=True)
    expect(row.locator("[data-test=epic-health]")).to_have_attribute("data-health", "slipping")
    expect(row.locator("[data-test=epic-health]")).to_contain_text(
        "1 spec slipping, up to 4 days; 1 blocked", use_inner_text=True
    )
    expect(row.locator("[data-test=epic-dates]")).to_have_text("2026-01-05 to 2026-03-01", use_inner_text=True)
    expect(row.locator("[data-wave]")).to_have_count(0)
    row.locator("button[aria-expanded]").click()
    expect(row.locator("[data-wave='1']")).to_contain_text("Screens", use_inner_text=True)
    expect(row.locator("[data-wave='1'] [data-test=wave-numbers]")).to_have_text(
        "0/2 done · ■ 1 blocked", use_inner_text=True
    )
    expect(row.locator("[data-wave='2'] [data-test=wave-numbers]")).to_have_text("1/2 done", use_inner_text=True)
    expect(row.locator("[data-wave='1'] [role=img]")).to_have_attribute("aria-label", "1 in progress, 1 blocked")
    expect(row.locator("[data-test=stage-mix]")).to_contain_text("executing 1", use_inner_text=True)
    risk = row.locator("[data-risk='S2']").inner_text()
    assert risk == "S2 Spec view: blocked on S1; slipping 4 days"
    expect(page.page.locator("[data-epic='20']")).to_contain_text("could not be read", use_inner_text=True)
    expect(page.page.locator("[data-epic='20'] [data-test=epic-next]")).to_contain_text("Not read")  # narrow too
    expect(page.page.locator("[data-test=view-cli]")).to_have_text(re.compile(r"^cq specs"), use_inner_text=True)
    page.shot("portfolio")
    assert page.console == []


def test_the_name_health_and_tag_filters_narrow_the_epics(page: Page) -> None:
    page.sign_in("#/portfolio")
    page.page.wait_for_selector("[data-epic='20']")
    shown = page.page.locator("[data-test=pf-shown]")
    page.page.fill("[data-test=filter-name]", "portal")
    expect(shown).to_have_text("1 of 2 epics", use_inner_text=True)
    page.page.fill("[data-test=filter-name]", "")
    page.page.click("[data-test=filter-health] [data-value=unreadable]")
    expect(page.page.locator("[data-epic='10']")).to_have_count(0)
    page.page.click("[data-test=filter-health] [data-value='']")
    page.page.select_option("[data-test=filter-tag]", "ui")
    expect(page.page.locator("[data-epic='20']")).to_have_count(0)
    expect(page.page.locator("[data-epic='10'] [data-test=epic-progress]")).to_have_text(
        "0/1 done · 1 blocked", use_inner_text=True
    )
    assert page.console == []


def test_the_gantt_groups_bars_by_epic_with_state_words_edges_today_and_the_undated(page: Page, tmp_path: Path) -> None:
    with clock_at(tmp_path, *BEHIND):
        page.sign_in("#/portfolio/gantt")
        page.page.wait_for_selector("[data-test=gantt] [data-bar]")
    bars = page.page.locator("[data-test=gantt] [data-bar]")
    assert [b.get_attribute("data-bar") for b in bars.all()] == ["11", "12", "13"]
    assert [b.get_attribute("data-state") for b in bars.all()] == ["building", "blocked", "open"]
    expect(page.page.locator("[data-bar='11']")).to_have_attribute("data-critical", "yes")
    expect(page.page.locator("[data-bar='12']")).to_have_attribute("data-critical", "no")
    expect(page.page.locator("[data-bar='13']")).to_have_attribute("data-milestone", "yes")
    assert "In progress ◆ critical" in (page.page.locator("[data-bar='11']").text_content() or "")
    assert "◆ critical" not in (page.page.locator("[data-bar='12']").text_content() or "")
    expect(page.page.locator("[data-group-bar='10']")).to_contain_text("25% done")
    expect(page.page.locator("[data-group='10']")).to_contain_text("4 specs · 1 done", use_inner_text=True)
    edges = [e.get_attribute("data-edge") for e in page.page.locator("[data-test=gantt] [data-edge]").all()]
    assert edges == ["11->12", "12->13"]
    # the local day; the UTC one is the 25th
    expect(page.page.locator("[data-test=today-line]")).to_have_attribute("data-today", "2026-12-24")
    expect(page.page.locator("[data-test=critical-path]")).to_have_text(
        "◆ Critical path: #11 → #13", use_inner_text=True
    )
    assert page.page.locator("[data-test=gantt-table] [data-bar-row='12']").inner_text().count("4 days") == 1
    undated = [u.get_attribute("data-undated") for u in page.page.locator("[data-test=undated] [data-undated]").all()]
    assert undated == ["15", "16"]
    page.shot("gantt")
    page.page.click("[data-group='10'] button")
    expect(bars).to_have_count(0)
    assert page.console == []


def test_the_zoom_changes_the_scale_and_the_epic_narrows_the_bars(page: Page) -> None:
    page.sign_in("#/portfolio/gantt")
    page.page.wait_for_selector("[data-test=gantt] [data-bar]")
    weekly = page.page.locator("[data-test=gantt]").get_attribute("width")
    page.page.click("[data-test=gantt-zoom] [data-value=month]")
    page.page.wait_for_selector("[data-test=gantt][data-zoom=month]")
    monthly = page.page.locator("[data-test=gantt]").get_attribute("width")
    assert float(monthly or 0) < float(weekly or 0)
    page.page.select_option("[data-test=gantt-epic]", "10")
    expect(page.page.locator("[data-undated]")).to_have_count(0)  # the epic's members have no loose specs
    expect(page.page.locator("[data-test=gantt] [data-bar]")).to_have_count(3)
    assert page.console == []


def test_an_epic_with_only_a_target_keeps_its_bar_over_its_specs(browser: Any, tmp_path: Path) -> None:  # noqa: ANN401
    work = FakeWork(nodes=(*NODES, ScheduleNode("10", target="2026-02-15", title="Portal epic")))
    portal = PortfolioHarness(tmp_path, work).start()
    context = new_context(browser)
    try:
        page = Page(context, portal, tmp_path)
        page.sign_in("#/portfolio/gantt")
        page.page.wait_for_selector("[data-group-bar='10'] .epic-track")
        track = page.page.locator("[data-group-bar='10'] .epic-track").get_attribute("width")
        assert float(track or 0) > 300  # January to March in weeks, not the one day of the target
        expect(page.page.locator("[data-target='10']")).to_have_count(1)
        assert page.console == []
    finally:
        context.close()
        portal.stop()


CONTRAST = """([ink, fill]) => {
  const light = (rgb) => rgb.match(/[0-9.]+/g).slice(0, 3).map((v) => v / 255)
    .map((c) => (c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4))
    .reduce((sum, c, i) => sum + c * [0.2126, 0.7152, 0.0722][i], 0);
  const [a, b] = [light(ink), light(fill)].sort((x, y) => y - x);
  return (a + 0.05) / (b + 0.05);
}"""
#: Every state, one of them with all three parts of the longest status.
SHOWN = (
    ScheduleNode("11", start="2026-01-05", end="2026-03-20", critical=True, slip_days=5, title="Board"),
    ScheduleNode("12", start="2026-01-10", end="2026-03-01", title="Spec view"),
    ScheduleNode("13", start="2026-02-01", end="2026-04-01", title="Epic view"),
    ScheduleNode("14", start="2026-01-02", end="2026-03-02", title="Done thing", phase="archive"),
)


def test_bars_share_the_legend_colours_read_at_4_5_and_no_status_is_cut(browser: Any, tmp_path: Path) -> None:  # noqa: ANN401
    portal = PortfolioHarness(tmp_path, FakeWork(nodes=SHOWN)).start()
    context = new_context(browser, viewport={"width": 980, "height": 900})
    try:
        page = Page(context, portal, tmp_path)
        page.sign_in("#/portfolio/gantt")
        page.page.wait_for_selector("[data-test=gantt] [data-bar]")
        css = "(e, p) => getComputedStyle(e)[p]"
        one = lambda selector, prop: page.page.locator(selector).first.evaluate(css, prop)  # noqa: E731
        for theme in ("light", "dark"):
            page.page.evaluate("(t) => document.documentElement.setAttribute('data-theme', t)", theme)
            for state in ("done", "building", "open", "blocked"):
                fill = one(f".gantt .state-{state} .bar-shape", "fill")
                assert fill == one(f".pf-legend .swatch-{state}", "backgroundColor"), (theme, state)
                inside = page.page.locator(f".gantt .state-{state} .bar-inside")
                assert inside.count() == (0 if state == "blocked" else 1), (theme, state)
                if inside.count():
                    ink = inside.evaluate(css, "fill")
                    assert page.page.evaluate(CONTRAST, [ink, fill]) >= 4.5, (theme, state)
            for part, legend in (("done", "done"), ("track", "rest")):
                shared = one(f".pf-legend .swatch-epic-{legend}", "backgroundColor")
                assert one(f".gantt .epic-{part}", "fill") == shared, (theme, part)
        status = page.page.locator(".gantt-name .note", has_text="5 days late")
        expect(status).to_have_text("In progress · critical path · 5 days late", use_inner_text=True)
        cut = page.page.eval_on_selector_all(
            ".gantt-name", "(rows) => rows.filter((r) => r.scrollHeight > r.clientHeight"
            " || [...r.querySelectorAll('.note')].some((n) => n.scrollWidth > n.clientWidth)).map((r) => r.textContent)"
        )  # fmt: skip
        assert cut == []
        assert page.console == []
    finally:
        context.close()
        portal.stop()


@pytest.fixture
def portfolio_over(browser: Any, tmp_path: Path) -> Iterator[Callable[..., Page]]:  # noqa: ANN401
    """Open the portfolio over a work source on a given day."""
    running: list[tuple[Any, Harness]] = []

    def start(work: Any, today: date | None = None) -> Page:  # noqa: ANN401
        portal, context = PortfolioHarness(tmp_path, work, today).start(), new_context(browser)
        running.append((context, portal))
        return Page(context, portal, Path(os.environ.get("BRICKSMITH_SHOTS") or tmp_path))

    yield start
    for context, portal in running:
        context.close()
        portal.stop()


def _themes(page: Page) -> None:
    for _ in range(2):
        assert violations(page.page) == []
        page.page.click("[data-test=theme]")


def test_an_overdue_epic_reads_late_in_the_table_and_on_the_calendar(portfolio_over: Callable[..., Page]) -> None:
    page = portfolio_over(Calm(_garden("2025-02-28", "2025-02-10", "2025-02-10", "2025-02-10")), date(2025, 3, 3))
    page.sign_in("#/portfolio")
    health = page.page.locator("[data-test=epic-health]")
    expect(health).to_have_text("Past target the target 2025-02-28 has passed", use_inner_text=True)
    expect(page.page.locator("[data-test=filter-health] [data-value=late]")).to_have_text("Late · 1")
    page.shot("portfolio-late")
    page.page.goto(f"{page.portal.url}/#/portfolio/gantt")
    note = page.page.locator("[data-group='10'] .note")
    expect(note).to_have_text("4 specs · 1 done · Past target")
    expect(note).to_have_attribute("title", "the target 2025-02-28 has passed")
    assert note.evaluate("(n) => n.scrollWidth <= n.clientWidth && n.closest('.gantt-name').scrollHeight <= 52")
    page.shot("gantt-late")
    _themes(page)
    assert page.console == []


def test_without_the_launcher_no_screen_speaks_of_dates_it_did_not_read(
    portfolio_over: Callable[..., Page], tmp_path: Path
) -> None:
    from tests.fixtures.portal_work import make_store  # noqa: PLC0415 - the builder behind the fixture

    (tmp_path / "store").mkdir()
    store = make_store.__wrapped__(tmp_path / "store")(GARDEN)  # type: ignore[attr-defined]
    page = portfolio_over(GitStoreSource(store))
    page.sign_in("#/portfolio")
    expect(page.page.locator("[data-test=dates-unread]")).to_contain_text("Dates are not read without the launcher.")
    expect(page.page.locator("[data-test=pf-delivered]")).to_contain_text("Not read: deliveries are not read without")
    expect(page.page.locator("[data-test=people-unread]")).to_contain_text("written on each epic")
    expect(page.page.locator("[data-test=epic-dates]")).to_have_text("Not read")
    figures = page.page.locator("[data-test=pf-figures]")
    expect(figures).to_contain_text("at least 1")
    expect(figures).to_contain_text("1 blocked · slipping is not known")
    expect(page.page.locator("[data-test=epic-health]")).to_contain_text("1 of 3 specs blocked")
    assert not re.search(r"on track|no dates|0 slipping", page.page.locator("main").inner_text(), re.IGNORECASE)
    page.shot("portfolio-no-launcher")
    _themes(page)
    page.page.goto(f"{page.portal.url}/#/portfolio/gantt")
    expect(page.page.locator("[data-test=gantt-empty]")).to_contain_text("dates are not read without the launcher")
    expect(page.page.locator("[data-test=undated]")).to_contain_text("Not known: dates are not read")
    assert "Every open spec" not in page.page.locator("main").inner_text()
    page.shot("gantt-no-launcher")
    assert page.console == []


def test_a_figure_over_the_epics_that_were_read_is_a_floor(portfolio_over: Callable[..., Page]) -> None:
    calm = _garden("2026-03-31", "2026-02-10", "2026-02-10", "2026-02-10", "2026-02-10")
    page = portfolio_over(Calm(calm, broken=True), date(2026, 1, 15))
    page.sign_in("#/portfolio")
    figures = page.page.locator("[data-test=pf-figures]")
    expect(figures.locator(".kpi", has_text="Specs at risk").locator(".kpi-value")).to_have_text("—")
    expect(figures.locator(".kpi", has_text="Specs done")).to_contain_text("in the epics that were read")
    page.page.select_option("[data-test=filter-tag]", "ui")
    expect(figures.locator(".kpi", has_text="Open epics")).to_contain_text("at least 1")
    expect(figures).to_contain_text("1 could not be read")
    page.page.goto(f"{page.portal.url}/#/portfolio/gantt")
    blocked = page.page.locator("[data-test=gantt-figures] .kpi", has_text="Blocked specs")
    expect(blocked).to_contain_text("not known while an epic could not be read")
    assert page.console == []


@pytest.mark.parametrize(("view", "read"), [("", "portfolio"), ("/gantt", "gantt")])
def test_a_refresh_that_fails_says_that_the_figures_are_old(page: Page, view: str, read: str) -> None:
    page.sign_in(f"#/portfolio{view}")
    expect(page.page.locator("[data-test=pf-source]")).to_be_visible()
    expect(page.page.locator("[data-test=behind]")).to_have_count(0)
    page.page.route(f"**/api/panels/portfolio/{read}*", lambda r: r.fulfill(status=503, body='{"error": "no answer"}'))
    page.page.click("[data-test=refresh]")
    behind = page.page.locator("[data-test=behind]")
    expect(behind).to_contain_text("may be out of date. no answer")
    expect(page.page.locator("[data-test=pf-source]")).to_be_visible()  # what was read stays
    page.shot(f"{read}-old")
    page.page.unroute(f"**/api/panels/portfolio/{read}*")
    behind.locator("button").click()
    expect(behind).to_have_count(0)


def test_the_calendar_holds_many_specs_without_a_date(portfolio_over: Callable[..., Page]) -> None:
    loose = tuple(ScheduleNode(str(n), title=f"Label the seedlings of bed {n}") for n in range(100, 700))
    page = portfolio_over(FakeWork(nodes=(*NODES, *loose)), date(2026, 1, 15))
    page.sign_in("#/portfolio/gantt")
    expect(page.page.locator("[data-test=undated] h2")).to_have_text("Without dates (602)")
    shown = page.page.locator("[data-undated]:visible")
    expect(shown).to_have_count(60)
    page.page.click("[data-test=undated] summary")
    expect(shown).to_have_count(602)
    page.page.click("[data-test=undated] summary")
    assert page.page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth")
    page.shot("gantt-many-undated")
    assert page.console == []


def _sown(*days: int, **kw: Any) -> Deliveries:  # noqa: ANN401 - the other fields of the answer
    return Deliveries(tuple(Delivery(str(n), f"2026-01-{2 + d:02d}", "2026-01-02") for n, d in enumerate(days)), **kw)


class Harvest(Calm):
    """Two readable epics with their own owner, team and target, and the deliveries a test sets."""

    def __init__(self, found: Deliveries | None = None, *, people: bool = True) -> None:
        garden = _garden("2026-04-01", "2026-02-10", "2026-02-10", "2026-02-10", "2026-02-10")
        super().__init__((*garden, ScheduleNode("30", target="2026-07-15", title="Orchard epic")))
        self.found, self.people = found or Deliveries(), people
        self.fails = False

    def deliveries(self, since: str) -> Deliveries:
        if self.fails:
            code = "sp-git-fetch"
            raise WorkError(code, "the store did not answer")
        return super().deliveries(since)

    def epics(self) -> list[SpecSummary]:
        first = super().epics()
        return [*first, replace(first[0], id="30", title="Orchard epic")]

    def epic(self, spec_id: str) -> Epic:
        found = super().epic("10")
        owner, team = ("ana", "nursery") if spec_id == "10" else ("bruno", "orchard")
        summary = replace(
            found.summary, id=spec_id, owner=owner if self.people else None, team=team if self.people else None
        )
        return replace(found, summary=summary)


def test_the_deliveries_and_lead_time_say_what_was_read(portfolio_over: Callable[..., Page]) -> None:
    work = Harvest(_sown(1, 2, 3, 4, 5, 6))
    page = portfolio_over(work, date(2026, 1, 15))
    page.sign_in("#/portfolio")
    delivered, lead = page.page.locator("[data-test=pf-delivered]"), page.page.locator("[data-test=pf-lead]")
    expect(delivered.locator(".kpi-value")).to_have_text("6")
    expect(delivered).to_contain_text("specs closed as done since 2025-12-17")
    expect(lead.locator(".kpi-value")).to_have_text("3.5")
    expect(lead).to_contain_text("creation to delivery, over 6 deliveries")
    page.shot("portfolio-delivered")
    _themes(page)
    reads = (
        (_sown(1, 2, 3, 4), "4", "—", "4 deliveries with a creation day; a median needs 5"),
        (Deliveries(), "0", "—", "no delivery since 2025-12-17"),
        (_sown(1, 2, 3, 4, 5, cut=True), "at least 5", "3", "not all deliveries were read"),
        (Deliveries(cut=True), "—", "—", "0 deliveries read with a creation day; a median needs 5"),
        (Deliveries(unread="deliveries are not read without the launcher"), "—", "—",
         "Not read: deliveries are not read without the launcher"),
    )  # fmt: skip
    for found, count, days, text in reads:
        work.found = found
        page.page.click("[data-test=refresh]")
        expect(lead).to_contain_text(text)
        expect(delivered.locator(".kpi-value")).to_have_text(count)
        expect(lead.locator(".kpi-value")).to_have_text(days)
    work.found = Deliveries(cut=True)
    page.page.click("[data-test=refresh]")
    expect(delivered).to_contain_text("Not all read: the activity read was cut")
    assert "no spec closed" not in delivered.inner_text()
    assert page.console == []


def test_a_failed_read_of_the_deliveries_keeps_the_table_and_a_failed_refresh_keeps_the_figures(
    portfolio_over: Callable[..., Page],
) -> None:
    work = Harvest(_sown(1, 2, 3, 4, 5))
    work.fails = True
    page = portfolio_over(work, date(2026, 1, 15))
    page.sign_in("#/portfolio")
    delivered, lead = page.page.locator("[data-test=pf-delivered]"), page.page.locator("[data-test=pf-lead]")
    for card in (delivered, lead):
        expect(card).to_contain_text("Not read: the specs could not be read (sp-git-fetch)")
        expect(card.locator(".kpi-value")).to_have_text("—")
    expect(page.page.locator("[data-epic='10']")).to_be_visible()
    page.shot("portfolio-deliveries-failed")
    work.fails = False
    delivered.locator("button").click()
    expect(delivered.locator(".kpi-value")).to_have_text("5")
    work.fails = True
    page.page.click("[data-test=refresh]")
    expect(page.page.locator("[data-test=behind]")).to_contain_text("may be out of date")
    expect(delivered.locator(".kpi-value")).to_have_text("5")  # what was read stays
    expect(lead.locator(".kpi-value")).to_have_text("3")


def test_owner_team_quarter_and_next_step_show_filter_and_group(portfolio_over: Callable[..., Page]) -> None:
    page = portfolio_over(Harvest(), date(2026, 1, 15))
    page.page.set_viewport_size({"width": 1440, "height": 900})
    page.sign_in("#/portfolio")
    first, second = page.page.locator("[data-epic='10']"), page.page.locator("[data-epic='30']")
    expect(first.locator("[data-test=epic-team]")).to_have_text("nursery")
    expect(first.locator("[data-test=epic-owner]")).to_have_text("ana")
    expect(first.locator("[data-test=epic-quarter]")).to_have_text("Q2 2026")
    expect(second.locator("[data-test=epic-quarter]")).to_have_text("Q3 2026")
    expect(page.page.locator("th", has_text="Next step")).to_have_count(1)
    link = first.locator("[data-test=epic-next] a")
    expect(link).to_have_text("S2 Bed 2")
    expect(link).to_have_attribute("href", "#/tasks/spec%3A12")
    page.shot("portfolio-owned")
    _themes(page)
    page.page.select_option("[data-test=filter-team]", "orchard")
    expect(first).to_have_count(0)
    page.page.select_option("[data-test=filter-team]", "")
    page.page.select_option("[data-test=filter-owner]", "ana")
    expect(second).to_have_count(0)
    page.page.select_option("[data-test=filter-owner]", "")
    page.page.click("[data-test=group-by] [data-value=quarter]")
    groups = page.page.locator("[data-quarter]")
    expect(groups).to_have_count(2)
    expect(groups.first).to_have_text("Q2 2026 · 1 epic", use_inner_text=True)
    page.shot("portfolio-by-quarter")
    page.page.set_viewport_size({"width": 980, "height": 900})
    expect(page.page.locator("th", has_text="Next step")).to_have_count(0)  # folded into the other cells
    for hook, text in (("epic-team", "team nursery"), ("epic-owner", "owner ana"), ("epic-quarter", "Q2 2026")):
        expect(first.locator(f"[data-test={hook}]")).to_have_text(text)
    expect(first.locator("[data-test=epic-next] a")).to_have_text("S2 Bed 2")
    assert page.console == []


def test_what_no_epic_has_is_absent_and_offers_no_filter(portfolio_over: Callable[..., Page]) -> None:
    work = Harvest(people=False)
    work.nodes = tuple(replace(n, target=None) for n in work.nodes)
    page = portfolio_over(work, date(2026, 1, 15))
    page.sign_in("#/portfolio")
    page.page.wait_for_selector("[data-epic='30']")
    for hook in ("epic-team", "epic-owner", "epic-quarter", "filter-team", "filter-owner", "group-by", "people-unread"):
        expect(page.page.locator(f"[data-test={hook}]")).to_have_count(0)
    assert "unassigned" not in page.page.locator("main").inner_text().lower()
    assert page.console == []


class Pruned(Harvest):
    """Epic 10 with an abandoned spec and one whose state could not be read, each listed before the open ones."""

    def epic(self, spec_id: str) -> Epic:
        found = super().epic(spec_id)
        first, *rest = found.members
        gone = replace(first, label="S8", title="Given up", status="dropped", stage="archive")
        hidden = replace(first, label="S9", title="Unseen", status="unverified", stage="archive")
        return replace(found, members=(gone, hidden, first, *rest) if spec_id == "10" else (gone, hidden))


def test_a_dropped_spec_is_counted_apart_and_one_not_read_is_said(portfolio_over: Callable[..., Page]) -> None:
    page = portfolio_over(Pruned(), date(2026, 1, 15))
    page.page.set_viewport_size({"width": 1440, "height": 900})
    page.sign_in("#/portfolio")
    some, none = page.page.locator("[data-epic='10']"), page.page.locator("[data-epic='30']")
    expect(some.locator("[data-test=epic-next]")).not_to_contain_text("Given up")
    expect(some.locator("[data-test=epic-next]")).not_to_contain_text("Unseen")
    expect(some.locator("[data-test=epic-progress]")).to_contain_text("1 not read · 1 dropped", use_inner_text=True)
    expect(none.locator("[data-test=epic-next]")).to_contain_text("Not read")
    expect(none.locator("[data-test=epic-health]")).to_have_attribute("data-health", "unread")
    expect(page.page.locator("[data-test=pf-figures]")).to_contain_text(
        "1 spec not read", use_inner_text=True
    )  # listed by both, counted once
    expect(page.page.locator(".pf-legend")).to_contain_text("Specs not read", use_inner_text=True)
    page.shot("portfolio-dropped")
    _themes(page)
    assert page.console == []


class Uncounted(FakeWork):
    """A launcher that did not count the tasks: every open spec and member says why."""

    def specs(self) -> list[SpecSummary]:
        return [replace(s, tasks_unread="work-timeout: launcher exceeded 30s") for s in super().specs()]

    def epic(self, spec_id: str) -> Epic:
        found = super().epic(spec_id)
        members = tuple(replace(m, tasks_unread="work-timeout: launcher exceeded 30s") for m in found.members)
        return replace(found, members=members)


def test_blocked_tasks_not_read_are_said_on_the_portfolio_and_the_gantt(
    portfolio_over: Callable[..., Page],
) -> None:
    page = portfolio_over(Uncounted(), date(2025, 1, 15))
    page.sign_in("#/portfolio")
    expect(page.page.locator("[data-test=pf-figures]")).to_contain_text("blocked tasks of")
    assert not re.search(r"on track|no spec at risk", page.page.locator("main").inner_text(), re.IGNORECASE)
    page.shot("portfolio-tasks-unread")
    page.page.goto(f"{page.portal.url}/#/portfolio/gantt")
    expect(page.page.locator("[data-test=tasks-unread]")).to_contain_text("Which specs are blocked was not all read")
    page.shot("gantt-tasks-unread")
    assert page.console == []


def test_the_gantt_never_says_no_spec_is_blocked_over_tasks_not_read(portfolio_over: Callable[..., Page]) -> None:
    page = portfolio_over(Uncounted(), date(2025, 1, 15))

    def none_known(route: Route) -> None:
        # every epic read and no bar known to be blocked: only the tasks not read keep "none" from being said
        sent = route.fetch()
        data = sent.json()
        data["unreadable"] = []
        data["bars"] = [{**bar, "state": "open"} for bar in data["bars"]]
        route.fulfill(response=sent, json=data)

    page.page.route(re.compile(r"/gantt(\?|$)"), none_known)
    page.sign_in("#/portfolio/gantt")
    figures = page.page.locator("[data-test=gantt-figures]")
    expect(figures).to_contain_text("not known while tasks were not all read", use_inner_text=True)
    expect(figures).to_contain_text("—", use_inner_text=True)
    assert page.console == []


class Partly(Harvest):
    """Epic 10 with a done, a blocked and an open spec, and as asked one not read and one whose tasks were not read."""

    def __init__(self, *, unread: bool, unchecked: bool, done: int = 1) -> None:
        super().__init__()
        self.unread, self.unchecked, self.shipped = unread, unchecked, done

    def epics(self) -> list[SpecSummary]:
        return [e for e in super().epics() if e.id == "10"]

    def epic(self, spec_id: str) -> Epic:
        found = super().epic(spec_id)
        first, second, third, fourth = found.members
        members = [
            replace(first, status="done" if self.shipped else "open"),
            replace(second, stage="blocked"),
            replace(third, status="unverified") if self.unread else third,
            replace(fourth, tasks_unread="work-timeout: launcher exceeded 30s") if self.unchecked else fourth,
        ]
        return replace(found, members=tuple(members))


@pytest.mark.parametrize(("unread", "unchecked"), [(False, False), (True, False), (False, True), (True, True)])
def test_done_and_blocked_are_floors_when_a_spec_was_not_read(
    portfolio_over: Callable[..., Page],
    unread: bool,  # noqa: FBT001
    unchecked: bool,  # noqa: FBT001
) -> None:
    page = portfolio_over(Partly(unread=unread, unchecked=unchecked), date(2026, 1, 15))
    done = "at least 1" if unread else "1"
    blocked = "at least 1" if unread or unchecked else "1"
    page.sign_in("#/portfolio")
    figures = page.page.locator("[data-test=pf-figures]")
    expect(figures.locator(".kpi", has_text="Specs done").locator(".kpi-value")).to_have_text(f"{done} of 4")
    expect(figures.locator(".kpi", has_text="Specs at risk")).to_contain_text(f"{blocked} blocked")
    row = page.page.locator("[data-epic='10']")
    progress = row.locator("[data-test=epic-progress]")
    expect(progress).to_contain_text(f"{done}/4 done · {blocked} blocked", use_inner_text=True)
    row.locator("button[aria-expanded]").click()
    numbers = row.locator("[data-test=wave-numbers]")
    expect(numbers).to_contain_text(f"{done}/4 done · ■ {blocked} blocked")
    for width in (980, 1440):
        page.page.set_viewport_size({"width": width, "height": 900})
        assert numbers.evaluate("(n) => n.scrollWidth <= n.clientWidth"), width
    page.shot(f"portfolio-floor-{int(unread)}{int(unchecked)}")
    page.page.goto(f"{page.portal.url}/#/portfolio/gantt")
    expect(page.page.locator("[data-group='10'] .note")).to_contain_text(f"4 specs · {done} done")
    expect(page.page.locator("[data-group-bar='10']")).to_contain_text("at least 25% done" if unread else "25% done")
    kpi = page.page.locator("[data-test=gantt-figures] .kpi", has_text="Blocked specs")
    expect(kpi.locator(".kpi-value")).to_have_text(blocked)
    page.shot(f"gantt-floor-{int(unread)}{int(unchecked)}")
    assert page.console == []


def test_a_floor_of_no_done_spec_is_a_dash_and_never_zero(portfolio_over: Callable[..., Page]) -> None:
    page = portfolio_over(Partly(unread=True, unchecked=True, done=0), date(2026, 1, 15))
    page.sign_in("#/portfolio")
    figures = page.page.locator("[data-test=pf-figures]")
    expect(figures.locator(".kpi", has_text="Specs done").locator(".kpi-value")).to_have_text("—")
    expect(page.page.locator("[data-test=epic-progress]")).to_contain_text("done: not known, of 4", use_inner_text=True)
    page.shot("portfolio-floor-none-done")
    _themes(page)
    page.page.goto(f"{page.portal.url}/#/portfolio/gantt")
    expect(page.page.locator("[data-group='10'] .note")).to_contain_text("done: not known")
    expect(page.page.locator("[data-group-bar='10']")).not_to_contain_text("% done")
    cut = page.page.eval_on_selector_all(
        ".gantt-name",
        "(rows) => rows.filter((r) => r.scrollHeight > r.clientHeight).map((r) => r.textContent)",
    )
    assert cut == []
    page.shot("gantt-floor-none-done")
    assert page.console == []


class Thirds(FakeWork):
    """One epic of three: two done and the third as ``third``."""

    def __init__(self, third: str, nodes: tuple[ScheduleNode, ...] = NODES) -> None:
        super().__init__(nodes=nodes)
        self.third = third

    def epics(self) -> list[SpecSummary]:
        return [s for s in super().epics() if s.id == "10"]

    def epic(self, spec_id: str) -> Epic:
        found = super().epic(spec_id)
        first, second, third, _ = found.members
        members = (
            replace(first, status="done", waiting_on=()),
            replace(second, status="done", stage="archive", waiting_on=()),
            replace(third, status=self.third, stage="archive", waiting_on=()),
        )
        return replace(found, members=members)


def test_a_share_with_a_spec_not_read_is_rounded_down(portfolio_over: Callable[..., Page]) -> None:
    page = portfolio_over(Thirds("unverified"), date(2026, 1, 15))
    page.sign_in("#/portfolio/gantt")
    expect(page.page.locator("[data-group-bar='10']")).to_contain_text("at least 66% done")
    bar = page.page.locator("[data-test=gantt-figures] .kpi", has_text="Slipping specs")
    expect(bar).to_contain_text("not known while a spec was not read")  # none is known to slip, not "0"
    _themes(page)
    page.shot("gantt-share-rounded-down")
    assert page.console == []


def test_an_unmerged_spec_says_not_merged_on_its_bar_and_in_the_counts(portfolio_over: Callable[..., Page]) -> None:
    page = portfolio_over(Thirds("unmerged"), date(2026, 1, 15))
    page.sign_in("#/portfolio")
    row = page.page.locator("[data-epic='10']")
    expect(row.locator("[data-test=epic-progress]")).to_contain_text("2/3 done · 1 not merged", use_inner_text=True)
    expect(row.locator(".segbar")).to_have_attribute("aria-label", "2 done, 1 not merged")
    expect(page.page.locator(".pf-legend")).to_contain_text("Specs not merged")
    row.locator("button[aria-expanded]").click()
    expect(row.locator("[data-test=stage-mix]")).to_contain_text("not merged 1")
    _themes(page)
    page.shot("portfolio-not-merged")
    page.page.goto(f"{page.portal.url}/#/portfolio/gantt")
    bar = page.page.locator("[data-bar='13']")
    expect(bar).to_have_attribute("data-state", "unmerged")
    expect(bar).to_contain_text("Not merged")
    _themes(page)
    page.shot("gantt-not-merged")
    assert page.console == []


def test_the_bar_label_of_a_row_says_the_floor_its_text_says(portfolio_over: Callable[..., Page]) -> None:
    page = portfolio_over(Partly(unread=False, unchecked=True), date(2026, 1, 15))
    page.sign_in("#/portfolio")
    bar = page.page.locator("[data-epic='10'] .segbar")
    expect(bar).to_have_attribute("aria-label", re.compile(r"at least 1 blocked"))
    assert page.console == []
