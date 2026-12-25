"""The BI screen in Chromium, offline over a fake workspace and a fake semantic model provider."""

from __future__ import annotations

import socket
import threading
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest
import uvicorn
from playwright.sync_api import expect

from bricksmith.portal.bi.semantic import AlreadyRunning, Model, Refresh, SemanticError
from bricksmith.portal.config import PortalConfig
from bricksmith.portal.panels.bi import BI
from bricksmith.portal.registry import Registry
from bricksmith.portal.server import create_portal
from bricksmith.portal.session import Session
from tests.unit.portal.browser.harness import TOKEN, Harness, Point
from tests.unit.portal.test_portal_bi import SEMANTIC, FakeProvider
from tests.unit.portal.test_portal_bi_dashboards import Fake as FakeWorkspace
from tests.unit.portal.test_portal_bi_dashboards import serialized

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from playwright.sync_api import Route

    from tests.fixtures.portal_browser import Page

TABLES = {"dashboards": ["Sales"], "stale_hours": 24, "semantic": SEMANTIC}


class BIHarness(Harness):
    """The portal with only the BI panel, over fakes."""

    def __init__(self, root: Path) -> None:
        project = root / "demo-project"
        project.mkdir()
        workspace = self.workspace = FakeWorkspace()
        now = datetime.now(UTC)
        workspace.updated = {
            "main.sales.orders": int((now - timedelta(hours=2)).timestamp() * 1000),
            "main.sales.items": int((now - timedelta(hours=50)).timestamp() * 1000),
        }
        self.provider = FakeProvider()
        self.provider.models = lambda: [Model("m1", "Sales"), Model("m2", "Costs")]  # type: ignore[method-assign]
        panel = BI(lambda _ctx: workspace, lambda _ctx, _settings: self.provider)
        registry = Registry.load(builtins=(), plugins=[Point(panel)])
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self.port = probe.getsockname()[1]
        self.url = f"http://127.0.0.1:{self.port}"
        self.session = Session(TOKEN)
        hosts = (f"127.0.0.1:{self.port}", f"localhost:{self.port}")
        config = PortalConfig(profile="bricksmith-free", refresh_seconds=600, tables={"bi": TABLES})
        self.app = create_portal(registry, project=project, config=config, allowed_hosts=hosts, session=self.session)
        self.server = uvicorn.Server(uvicorn.Config(self.app, host="127.0.0.1", port=self.port, log_level="error"))
        self._thread = threading.Thread(target=self.server.run, daemon=True)


PORTAL_FIXTURE = "bi_portal"  # the portal the shared ``page`` fixture signs in to


@pytest.fixture
def bi_portal(tmp_path: Path) -> Iterator[BIHarness]:
    started = BIHarness(tmp_path).start()
    yield started  # type: ignore[misc]
    started.stop()


def test_the_dashboards_tab_shows_owner_and_the_freshness_of_every_source_table(page: Page) -> None:
    page.sign_in("#/bi/dashboards")
    row = page.page.locator("[data-test=dashboard][data-id=d1]")
    row.wait_for()
    expect(row).to_contain_text("owner@example.com", use_inner_text=True)
    expect(row.locator("[data-test=state]")).to_have_text("! stale", use_inner_text=True)
    detail = page.page.locator("[data-test=detail][data-detail=d1]")
    table = "[data-test=table][data-name='main.sales.{}'] [data-test=table-state]"
    expect(detail.locator(table.format("orders"))).to_have_text("✓ fresh", use_inner_text=True)
    expect(detail.locator(table.format("items"))).to_have_text("! stale", use_inner_text=True)
    expect(detail.locator("[data-test=unresolved]")).to_contain_text("view_in_schema", use_inner_text=True)
    page.page.fill("[data-test=search]", "no such dashboard")
    expect(row).to_have_count(0)
    page.page.fill("[data-test=search]", "")
    row.wait_for()
    expect(page.page.locator("[data-test=screen-footer]")).to_contain_text("Source:", use_inner_text=True)
    page.shot("bi-dashboards")
    assert not page.console


def test_the_models_tab_shows_history_and_refresh_warns_when_already_running(page: Page, bi_portal: BIHarness) -> None:
    page.sign_in("#/bi/models")
    sales = page.page.locator("[data-test=model][data-id=m1]")
    sales.wait_for()
    expect(sales.locator("[data-test=state]")).to_have_text("✓ completed", use_inner_text=True)
    expect(page.page.locator("[data-test=model][data-id=m2] [data-test=state]")).to_have_text(
        "✕ failed", use_inner_text=True
    )
    page.page.wait_for_selector("[data-test=detail][data-detail=m2] [data-test=refresh-row]")
    sales.locator("[data-test=refresh-model]").click()
    page.page.wait_for_selector("[data-test=notice][data-kind=ok]")
    assert bi_portal.provider.triggered == ["m1"]
    bi_portal.provider.trigger_error = AlreadyRunning("m1")
    sales.locator("[data-test=refresh-model]").click()
    page.page.wait_for_selector("[data-test=notice][data-kind=warning]")
    expect(page.page.locator("[data-test=notice]")).to_contain_text("already running", use_inner_text=True)
    assert bi_portal.provider.triggered == ["m1"]
    page.shot("bi-models")
    assert not page.console


def test_the_summary_in_the_header_counts_what_waits(page: Page) -> None:
    page.sign_in("#/bi")
    page.page.wait_for_selector("[data-test=dashboard]")
    expect(page.page.locator("[data-test=summary-text]")).to_contain_text("1 with stale data", use_inner_text=True)


def test_a_history_that_cannot_be_read_leaves_no_figure_looking_exact(page: Page, bi_portal: BIHarness) -> None:
    read = bi_portal.provider.history

    def history(model: str, top: int = 10) -> list[Refresh]:
        if model == "m2":
            msg = "the refresh history could not be read"
            raise SemanticError(msg)
        return read(model, top)

    bi_portal.provider.history = history  # type: ignore[method-assign]
    page.sign_in("#/bi/models")
    page.page.wait_for_selector("[data-test=model]")
    figures = page.page.locator("[data-test=figures]")
    expect(figures).to_contain_text("Semantic models", use_inner_text=True)
    expect(figures).not_to_contain_text("Latest refresh failed", use_inner_text=True)
    expect(figures).not_to_contain_text("Refreshing now", use_inner_text=True)
    expect(page.page.locator("[data-test=unread]")).to_contain_text("1 of 2 semantic models", use_inner_text=True)
    expect(page.page.locator("[data-test=summary-text]")).to_contain_text("(0 failed, 1 could not be read: Costs)")
    page.shot("bi-unread")


def test_an_unreadable_table_leaves_no_stale_figure_looking_exact(page: Page, bi_portal: BIHarness) -> None:
    del bi_portal.workspace.updated["main.sales.items"]  # the one stale table: now nothing is known to be stale
    page.sign_in("#/bi")
    row = page.page.locator("[data-test=dashboard][data-id=d1]")
    expect(row).to_contain_text("2 of 3 not read", use_inner_text=True)
    expect(row.locator("[data-test=state]")).to_have_text("? unknown", use_inner_text=True)
    figures = page.page.locator("[data-test=figures]")
    expect(figures).to_contain_text("Source tables read\n1", use_inner_text=True)
    expect(figures).not_to_contain_text("stale", ignore_case=True, use_inner_text=True)
    expect(page.page.locator("[data-test=unread-tables]")).to_be_visible()
    expect(page.page.locator("[data-test=summary-text]")).to_contain_text("1 with a source that could not be read")


def test_a_stale_count_beside_an_unread_source_is_a_floor(page: Page, bi_portal: BIHarness) -> None:
    del bi_portal.workspace.updated["main.sales.orders"]
    page.sign_in("#/bi")
    expect(page.page.locator("[data-test=dashboard][data-id=d1]")).to_contain_text(
        "at least 1 of 3", use_inner_text=True
    )
    expect(page.page.locator("[data-test=figures]")).to_contain_text(
        "Stale source tables\nat least 1", use_inner_text=True
    )


def _refuse_the_screens_read(page: Page) -> None:
    """Reload with the shell's own read of ``/api/panels`` answered and every later one refused."""
    seen: list[str] = []

    def answer(route: Route) -> None:
        seen.append(route.request.url)
        if len(seen) == 1:
            route.continue_()
        else:
            route.fulfill(status=503, json={"error": "source down"})

    page.page.route("**/api/panels", answer)
    page.page.reload()


def test_a_refused_mode_read_is_shown_where_the_refresh_would_be(page: Page) -> None:
    page.sign_in("#/bi/models")
    _refuse_the_screens_read(page)
    error = page.page.locator("[data-test=bi] [data-test=error]")
    expect(error).to_contain_text("source down", use_inner_text=True)
    page.page.unroute("**/api/panels")
    error.locator("button").click()
    expect(page.page.locator("[data-test=refresh-model]")).to_have_count(2)


def test_a_later_read_that_fails_says_what_is_shown_is_behind(page: Page) -> None:
    page.sign_in("#/bi/models")
    page.page.wait_for_selector("[data-test=model]")
    page.page.route("**/api/panels/bi/semantic", lambda r: r.fulfill(status=503, json={"error": "source down"}))
    page.page.click("[data-test=refresh]")
    behind = page.page.locator("[data-test=behind]")
    expect(behind).to_contain_text("out of date", use_inner_text=True)
    page.page.unroute("**/api/panels/bi/semantic")
    behind.locator("button").click()
    expect(behind).to_have_count(0)


@pytest.mark.parametrize(
    ("view", "read", "empty", "text"),
    [
        ("#/bi", "catalog", {"reason": "", "dashboards": [], "missing": [], "stale_hours": 24}, "No dashboards"),
        ("#/bi/models", "semantic", {"reason": "", "provider": "powerbi", "models": []}, "No semantic models"),
    ],
)
def test_a_failed_or_empty_read_shows_no_figure(
    page: Page, view: str, read: str, empty: dict[str, object], text: str
) -> None:
    pattern = f"**/api/panels/bi/{read}"
    page.page.route(pattern, lambda r: r.fulfill(status=503, json={"error": "source down"}))
    page.sign_in(view)
    screen = page.page.locator("[data-test=bi]")
    expect(screen.locator("[data-test=error]")).to_contain_text("source down", use_inner_text=True)
    expect(screen.locator("[data-test=figures]")).to_have_count(0)
    expect(page.page.locator("[data-test=summary-text]")).to_have_count(0)
    tab = screen.locator(f"nav.tabs a[data-view={'models' if read == 'semantic' else 'dashboards'}]")
    expect(tab.locator(".tab-count")).to_have_count(0)
    page.page.unroute(pattern)
    page.page.route(pattern, lambda r: r.fulfill(json=empty))
    screen.locator("[data-test=error] button").click()
    expect(screen).to_contain_text(text, use_inner_text=True)
    expect(screen.locator("[data-test=figures]")).to_have_count(0)


def test_tab_counts_missing_names_and_a_filter_that_matches_nothing(
    page: Page, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(TABLES, "dashboards", ["Sales", "Gone board"])
    page.sign_in("#/bi")
    screen = page.page.locator("[data-test=bi]")
    expect(screen.locator("[data-test=missing]")).to_contain_text(
        "entry 2 of [portal.bi] dashboards", use_inner_text=True
    )
    expect(screen.locator("nav.tabs .tab-count")).to_have_text(["1", "2"], use_inner_text=True)
    page.page.fill("[data-test=search]", "zzz")
    expect(screen).to_contain_text("No dashboard matches this filter.", use_inner_text=True)


def test_failed_and_running_counts_beside_an_unread_history_are_floors(page: Page, bi_portal: BIHarness) -> None:
    read = bi_portal.provider.history

    def history(model: str, top: int = 10) -> list[Refresh]:
        if model == "m3":
            msg = "the refresh history could not be read"
            raise SemanticError(msg)
        if model == "m1":
            return [Refresh("running", datetime.now(UTC).isoformat())]
        return read(model, top)

    bi_portal.provider.history = history  # type: ignore[method-assign]
    bi_portal.provider.models = lambda: [Model("m1", "Sales"), Model("m2", "Costs"), Model("m3", "Stock")]  # type: ignore[method-assign]
    page.sign_in("#/bi/models")
    figures = page.page.locator("[data-test=figures]")
    expect(figures).to_contain_text("Latest refresh failed\nat least 1", use_inner_text=True)
    expect(figures).to_contain_text("Refreshing now\nat least 1", use_inner_text=True)
    unread = page.page.locator("[data-test=model][data-id=m3]")
    expect(unread).to_contain_text("none read", use_inner_text=True)
    expect(unread.locator("td").nth(2)).to_have_text("—", use_inner_text=True)  # Started
    expect(unread.locator("td").nth(3)).to_have_text("—", use_inner_text=True)  # Duration


def test_a_dashboard_that_was_not_found_has_the_same_state_everywhere(
    page: Page, bi_portal: BIHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(TABLES, "dashboards", ["Sales", "Harvest"])
    fresh = int(datetime.now(UTC).timestamp() * 1000)
    bi_portal.workspace.updated = dict.fromkeys(bi_portal.workspace.updated, fresh)
    bi_portal.workspace.dashboards["d1"].serialized_dashboard = serialized("SELECT * FROM main.sales.orders")
    bi_portal.provider.histories["m2"] = [Refresh("completed", "t3", "t4")]
    page.sign_in("#/bi")
    missing = page.page.locator("[data-test=missing]")
    expect(missing).to_contain_text(
        "1 declared dashboard not found in the workspace: entry 2 of [portal.bi] dashboards."
    )
    expect(missing.locator(".state")).to_have_text("? unknown", use_inner_text=True)
    expect(page.page.locator("[data-test=summary-text]")).to_contain_text(
        "1 declared but not found: entry 2 of [portal.bi] dashboards"
    )
    expect(page.page.locator("[data-test=figures]")).not_to_contain_text("stale", ignore_case=True)
    expect(page.page.locator("[data-panel=bi] .sr-only[data-state]").first).to_have_text("unknown")
    page.shot("bi-missing")
    assert page.console == []
