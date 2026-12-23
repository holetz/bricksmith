"""The portfolio and Gantt screens in Chromium, offline over a fake schedule."""

from __future__ import annotations

import re
import socket
import threading
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, cast

import pytest
import uvicorn
from playwright.sync_api import expect

from bricksmith.portal.config import PortalConfig
from bricksmith.portal.panels.portfolio import Portfolio
from bricksmith.portal.registry import Registry
from bricksmith.portal.server import create_portal
from bricksmith.portal.session import Session
from bricksmith.portal.work import ScheduleNode
from tests.fixtures.portal_browser import Page, new_context
from tests.unit.portal.browser.harness import TOKEN, Harness
from tests.unit.portal.test_portal_portfolio import NODES, FakeWork

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path


class Point:
    name = "portfolio"

    def __init__(self, panel: Portfolio) -> None:
        self.panel = panel

    def load(self) -> Portfolio:
        return self.panel


class PortfolioHarness(Harness):
    """The portal with only the portfolio panel, over an in-memory work source."""

    def __init__(self, root: Path, work: FakeWork | None = None) -> None:
        project = root / "demo-project"
        project.mkdir()
        registry = Registry.load(builtins=(), plugins=[Point(Portfolio(cast("Any", work or FakeWork())))])  # type: ignore[arg-type]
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
    expect(figures).to_contain_text("1 blocked · 1 slipping", use_inner_text=True)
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


def test_the_gantt_groups_bars_by_epic_with_state_words_edges_today_and_the_undated(page: Page) -> None:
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
    assert (
        page.page.locator("[data-test=today-line]").get_attribute("data-today") == datetime.now(UTC).date().isoformat()
    )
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
