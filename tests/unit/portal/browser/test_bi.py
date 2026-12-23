"""The BI screen in Chromium, offline over a fake workspace and a fake semantic model provider."""

from __future__ import annotations

import socket
import threading
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest
import uvicorn
from playwright.sync_api import expect

from bricksmith.portal.bi.semantic import AlreadyRunning, Model, SemanticError
from bricksmith.portal.config import PortalConfig
from bricksmith.portal.panels.bi import BI
from bricksmith.portal.registry import Registry
from bricksmith.portal.server import create_portal
from bricksmith.portal.session import Session
from tests.unit.portal.browser.harness import TOKEN, Harness, Point
from tests.unit.portal.test_portal_bi import SEMANTIC, FakeProvider
from tests.unit.portal.test_portal_bi_dashboards import Fake as FakeWorkspace

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from bricksmith.portal.bi.semantic import Refresh
    from tests.fixtures.portal_browser import Page

TABLES = {"dashboards": ["Sales"], "stale_hours": 24, "semantic": SEMANTIC}


class BIHarness(Harness):
    """The portal with only the BI panel, over fakes."""

    def __init__(self, root: Path) -> None:
        project = root / "demo-project"
        project.mkdir()
        workspace = FakeWorkspace()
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
    expect(page.page.locator("[data-test=summary-text]")).to_have_count(0)
