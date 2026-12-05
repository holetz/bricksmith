"""The costs screen in Chromium, offline: the real portal over fake SQL results and a fake Jobs API."""

from __future__ import annotations

import socket
import threading
import time
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest
from playwright.sync_api import expect

from bricksmith.app.access import Access
from bricksmith.portal.config import PortalConfig
from bricksmith.portal.panels.costs import Costs
from bricksmith.portal.registry import Registry
from bricksmith.portal.server import create_portal
from bricksmith.portal.session import Session, link
from tests.unit.portal.test_portal_costs import DAILY, FAILED, FakeSql
from tests.unit.portal.test_portal_costs_panel import Jobs

uvicorn = pytest.importorskip("uvicorn")

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from tests.unit.portal.browser.conftest import Page

TOKEN = "e" * 40
NOW = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)


class Point:
    """A fake entry point."""

    def __init__(self, value: object) -> None:
        """Hold the panel."""
        self.name, self.value = "costs", value

    def load(self) -> object:
        """Return the panel."""
        return self.value


class Portal:
    """The portal with the costs panel, on a free port, over the fakes."""

    def __init__(self, root: Path, budget: str) -> None:
        """Write the project (bundle and budget), build the panel and the app."""
        project = root / "demo-project"
        project.mkdir()
        (project / "databricks.yml").write_text("bundle:\n  name: demo\n", encoding="utf-8")
        if budget:
            (project / "bricksmith.toml").write_text(f"[ops.budgets]\n{budget}\n", encoding="utf-8")
        self.sql = FakeSql(DAILY, FAILED)
        costs = Costs(
            lambda _profile: SimpleNamespace(jobs=Jobs()), sdk=True, now=lambda: NOW, runner=lambda _c, _w: self.sql
        )
        registry = Registry.load(builtins=(), plugins=[Point(costs)])
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self.port = probe.getsockname()[1]
        self.url = f"http://127.0.0.1:{self.port}"
        self.session = Session(TOKEN)
        self.app = create_portal(
            registry, project=project, config=PortalConfig(profile="free", warehouse="wh1", refresh_seconds=30),
            allowed_hosts=(f"127.0.0.1:{self.port}",), session=self.session,
            access=Access(local_author="ana@example.com"),
        )  # fmt: skip
        self.server = uvicorn.Server(uvicorn.Config(self.app, host="127.0.0.1", port=self.port, log_level="error"))
        self._thread = threading.Thread(target=self.server.run, daemon=True)

    def link(self) -> str:
        """Return a fresh one-use link."""
        return link(self.session, "127.0.0.1", self.port)

    def start(self) -> Portal:
        """Serve in a thread and wait until the server accepts connections."""
        self._thread.start()
        for _ in range(200):
            if self.server.started:
                return self
            time.sleep(0.05)
        msg = "the portal did not start"
        raise RuntimeError(msg)

    def stop(self) -> None:
        """Stop serving."""
        self.server.should_exit = True
        self._thread.join(timeout=10)


@pytest.fixture
def budget() -> str:
    """The ``[ops.budgets]`` body of the project."""
    return "max_monthly_cost = 30"


@pytest.fixture
def served(tmp_path: Path, budget: str) -> Iterator[Portal]:
    """The portal over the fakes."""
    started = Portal(tmp_path, budget).start()
    yield started
    started.stop()


@pytest.fixture
def portal(served: Portal) -> Portal:
    """Alias the portal as the ``portal`` the shared ``page`` fixture signs in to."""
    return served


def test_the_panel_is_in_engineering_with_its_state_word(page: Page) -> None:
    page.sign_in()
    assert [s.lower() for s in page.page.locator(".nav-group h2").all_inner_texts()] == ["engineering"]
    state = page.page.locator(".nav-group [data-panel=costs] [data-state]").inner_text().split()[-1]
    assert state == "attention"
    assert page.page.locator("[data-panel=costs] .count").inner_text() == "1"
    assert page.console == []


def test_the_screen_shows_kpis_tables_charts_and_the_over_budget_alert_in_text(page: Page) -> None:
    page.sign_in("#/costs")
    page.page.wait_for_selector("[data-test=kpis]")
    assert page.page.locator("[data-test=kpi-dbus]").inner_text() == "54.0"
    assert page.page.locator("[data-test=kpi-cost]").inner_text() == "37.80 USD"
    assert page.page.locator("[data-test=kpi-failed]").inner_text() == "2"
    assert page.page.locator("[data-test=kpi-wasted]").inner_text() == "4.20 USD"
    assert page.page.locator("[data-test=scope]").inner_text().startswith("bundle demo · 2 jobs")
    expect(page.page.locator("[data-test=daily-chart] canvas")).to_be_visible()
    expect(page.page.locator("[data-test=burn-cost] canvas")).to_be_visible()
    assert page.page.locator("[data-test=daily-table] tbody tr").count() == 4
    jobs = page.page.locator("[data-test=top-jobs] tbody tr")
    assert jobs.count() == 2
    assert "load_orders" in jobs.first.inner_text()
    assert "23.80 USD" in jobs.first.inner_text()
    assert page.page.locator("[data-test=wasted] tbody tr").count() == 2
    assert "900" in page.page.locator("[data-run='900']").inner_text()
    alert = page.page.locator("[data-test=budget-alert]").inner_text()
    assert "over the budget of 30" in alert
    assert page.page.locator("[data-test=budget] [data-budget-state]").first.inner_text().endswith("over budget")
    assert page.page.locator("[data-test=statements]").inner_text() == "4"
    assert page.page.locator("[data-test=warehouse-dbus]").inner_text() == "2.5 DBU"
    assert page.page.locator("[data-test=source]").inner_text() == "Databricks billing system tables"
    assert "/api/2.0/sql/statements" in page.page.locator("[data-test=cli]").inner_text()
    page.shot("portal-costs")
    assert page.console == []


def test_the_window_and_the_read_again_button_ask_the_warehouse_again(page: Page, served: Portal) -> None:
    page.sign_in("#/costs")
    page.page.wait_for_selector("[data-test=kpis]")
    # the shell's summary read already filled the cache for the default window: the screen reuses it
    assert page.page.locator("[data-test=cache]").inner_text().startswith("Cached ")
    before = len(served.sql.calls)
    assert before == 4
    page.page.select_option("[data-test=window]", "7")
    expect(page.page.locator("[data-test=daily-table] tbody tr")).to_have_count(2)
    assert len(served.sql.calls) == before + 4
    page.page.click("[data-test=read-again]")
    expect(page.page.locator("[data-test=statements]")).to_have_text("12")
    assert page.page.locator("[data-test=cache]").inner_text().startswith("Read just now")
    assert page.console == []


@pytest.mark.parametrize("budget", [""])
def test_without_a_budget_the_screen_says_how_to_declare_one(page: Page) -> None:
    page.sign_in("#/costs")
    page.page.wait_for_selector("[data-test=budget]")
    assert "max_monthly_cost" in page.page.locator("[data-test=no-budget]").inner_text()
    assert page.page.locator("[data-test=budget-alert]").count() == 0
    assert page.page.locator(".nav-group [data-panel=costs] [data-state]").inner_text().split()[-1] == "ok"
    assert page.console == []
