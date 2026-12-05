"""The portfolio and Gantt screens in Chromium, offline over a fake schedule."""

from __future__ import annotations

import socket
import threading
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, cast

import pytest
import uvicorn

from bricksmith.portal.config import PortalConfig
from bricksmith.portal.panels.portfolio import Portfolio
from bricksmith.portal.registry import Registry
from bricksmith.portal.server import create_portal
from bricksmith.portal.session import Session
from tests.unit.portal.browser.harness import TOKEN, Harness
from tests.unit.portal.test_portal_portfolio import FakeWork

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from tests.unit.portal.browser.conftest import Page


class Point:
    name = "portfolio"

    def __init__(self, panel: Portfolio) -> None:
        self.panel = panel

    def load(self) -> Portfolio:
        return self.panel


class PortfolioHarness(Harness):
    """The portal with only the portfolio panel, over an in-memory work source."""

    def __init__(self, root: Path) -> None:
        project = root / "demo-project"
        project.mkdir()
        registry = Registry.load(builtins=(), plugins=[Point(Portfolio(cast("Any", FakeWork())))])  # type: ignore[arg-type]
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


@pytest.fixture
def portal(tmp_path: Path) -> Iterator[PortfolioHarness]:
    started = PortfolioHarness(tmp_path).start()
    yield started  # type: ignore[misc]
    started.stop()


def test_the_portfolio_shows_wave_progress_stage_mix_and_members_at_risk(page: Page) -> None:
    page.sign_in("#/portfolio")
    page.page.wait_for_selector("[data-test=portfolio-view] [data-epic='10']")
    row = page.page.locator("[data-epic='10']")
    assert "Screens" in row.locator("[data-wave='1']").inner_text()
    assert row.locator("[data-wave='1'] [data-test=wave-numbers]").inner_text() == "0/2 done · ■ 1 blocked"
    assert row.locator("[data-wave='2'] [data-test=wave-numbers]").inner_text() == "1/2 done"
    assert row.locator("[data-wave='1'] [role=progressbar]").get_attribute("aria-valuenow") == "0"
    assert "executing 1" in row.locator("[data-test=stage-mix]").inner_text()
    risk = row.locator("[data-risk='S2']").inner_text()
    assert risk == "S2 Spec view: blocked on S1; slipping 4 days"
    assert row.locator("[data-test=epic-dates]").inner_text() == "2026-01-05 to 2026-03-01"
    assert "could not be read" in page.page.locator("[data-epic='20']").inner_text()
    assert page.page.locator("[data-test=view-cli]").inner_text().startswith("cq specs")
    page.shot("portfolio")
    assert page.console == []


def test_the_tag_filter_narrows_the_epics(page: Page) -> None:
    page.sign_in("#/portfolio")
    page.page.wait_for_selector("[data-epic='20']")
    page.page.select_option("[data-test=filter-tag]", "ui")
    page.page.wait_for_function("() => !document.querySelector(\"[data-epic='20']\")")
    assert page.page.locator("[data-epic='10'] [data-wave='1'] [data-test=wave-numbers]").inner_text() == (
        "0/1 done · ■ 1 blocked"
    )
    assert page.console == []


def test_the_gantt_draws_bars_edges_the_critical_path_today_and_the_undated(page: Page) -> None:
    page.sign_in("#/portfolio/gantt")
    page.page.wait_for_selector("[data-test=gantt] [data-bar]")
    bars = page.page.locator("[data-test=gantt] [data-bar]")
    assert [b.get_attribute("data-bar") for b in bars.all()] == ["11", "12", "13"]
    assert page.page.locator("[data-bar='11']").get_attribute("data-critical") == "yes"
    assert page.page.locator("[data-bar='12']").get_attribute("data-critical") == "no"
    assert page.page.locator("[data-bar='13']").get_attribute("data-milestone") == "yes"
    assert "◆ critical" in (page.page.locator("[data-bar='11']").text_content() or "")
    assert "◆ critical" not in (page.page.locator("[data-bar='12']").text_content() or "")
    edges = [e.get_attribute("data-edge") for e in page.page.locator("[data-test=gantt] [data-edge]").all()]
    assert edges == ["11->12", "12->13"]
    assert (
        page.page.locator("[data-test=today-line]").get_attribute("data-today") == datetime.now(UTC).date().isoformat()
    )
    assert page.page.locator("[data-test=critical-path]").inner_text() == "◆ Critical path: #11 → #13"
    assert page.page.locator("[data-test=gantt-table] [data-bar-row='12']").inner_text().count("4 days") == 1
    undated = [u.get_attribute("data-undated") for u in page.page.locator("[data-test=undated] [data-undated]").all()]
    assert undated == ["15", "16"]
    page.shot("gantt")
    assert page.console == []


def test_the_zoom_changes_the_scale_and_the_epic_narrows_the_bars(page: Page) -> None:
    page.sign_in("#/portfolio/gantt")
    page.page.wait_for_selector("[data-test=gantt] [data-bar]")
    weekly = page.page.locator("[data-test=gantt]").get_attribute("width")
    page.page.click("[data-zoom=month]")
    page.page.wait_for_selector("[data-test=gantt][data-zoom=month]")
    monthly = page.page.locator("[data-test=gantt]").get_attribute("width")
    assert float(monthly or 0) < float(weekly or 0)
    page.page.select_option("[data-test=gantt-epic]", "10")
    page.page.wait_for_function(  # the epic's members have no loose specs
        "() => document.querySelector('[data-test=gantt] [data-bar]') && !document.querySelector('[data-undated]')"
    )
    assert page.page.locator("[data-test=gantt] [data-bar]").count() == 3
    assert page.console == []
