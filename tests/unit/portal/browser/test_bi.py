"""The BI screen in Chromium, offline over a fake workspace and a fake semantic model provider."""

from __future__ import annotations

import socket
import threading
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest
import uvicorn

from bricksmith.portal.bi.semantic import AlreadyRunning, Model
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

    from tests.unit.portal.browser.conftest import Page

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


@pytest.fixture
def portal(tmp_path: Path) -> Iterator[BIHarness]:
    started = BIHarness(tmp_path).start()
    yield started  # type: ignore[misc]
    started.stop()


def test_the_dashboards_tab_shows_owner_and_the_freshness_of_every_source_table(page: Page) -> None:
    page.sign_in("#/bi/dashboards")
    row = page.page.locator("[data-test=dashboard][data-id=d1]")
    row.wait_for()
    assert "owner@example.com" in row.inner_text()
    assert row.locator("[data-test=state]").inner_text() == "! stale"
    assert (
        row.locator("[data-test=table][data-name='main.sales.orders'] [data-test=table-state]").inner_text()
        == "✓ fresh"
    )
    assert (
        row.locator("[data-test=table][data-name='main.sales.items'] [data-test=table-state]").inner_text() == "! stale"
    )
    assert "view_in_schema" in row.locator("[data-test=unresolved]").inner_text()
    assert "Source:" in page.page.locator("[data-test=screen-footer]").inner_text()
    page.shot("bi-dashboards")
    assert not page.console


def test_the_models_tab_shows_history_and_refresh_warns_when_already_running(page: Page, portal: BIHarness) -> None:
    page.sign_in("#/bi/models")
    sales = page.page.locator("[data-test=model][data-id=m1]")
    sales.wait_for()
    assert sales.locator("[data-test=state]").inner_text() == "✓ fresh"
    assert page.page.locator("[data-test=model][data-id=m2] [data-test=state]").inner_text() == "✕ failed"
    sales.locator("[data-test=refresh-model]").click()
    page.page.wait_for_selector("[data-test=notice][data-kind=ok]")
    assert portal.provider.triggered == ["m1"]
    portal.provider.trigger_error = AlreadyRunning("m1")
    sales.locator("[data-test=refresh-model]").click()
    page.page.wait_for_selector("[data-test=notice][data-kind=warning]")
    assert "already running" in page.page.locator("[data-test=notice]").inner_text()
    assert portal.provider.triggered == ["m1"]
    page.shot("bi-models")
    assert not page.console


def test_the_summary_in_the_header_counts_what_waits(page: Page) -> None:
    page.sign_in("#/bi")
    page.page.wait_for_selector("[data-test=dashboard]")
    assert "1 with stale data" in page.page.locator("[data-test=summary-text]").inner_text()
