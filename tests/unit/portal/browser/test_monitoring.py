"""The monitoring screens in Chromium, offline: the real portal over the app's fake operations of both monitors."""
# ruff: noqa: PT018 - dense assertions over a page's visible state, and fakes that ignore their arguments

from __future__ import annotations

import json
import socket
import threading
import time
from typing import TYPE_CHECKING, Any

import pytest
import uvicorn
from playwright.sync_api import expect

from bricksmith.app.access import Access
from bricksmith.portal import monitoring
from bricksmith.portal.config import PortalConfig
from bricksmith.portal.registry import Registry
from bricksmith.portal.server import create_portal
from bricksmith.portal.session import Session, link
from tests.unit.app.browser.harness import FakeModel, FakeSettings, FakeStability, Probe

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from tests.unit.portal.browser.conftest import Page

TOKEN = "c" * 40
TABLES = {"monitoring": {"scope": "main.mon", "settings_table": "main.mon.settings"}}
PSI = "orders|amount|psi|2026-01"


class Monitoring:
    """The portal with the two monitoring panels, served on a free port over the fake operations."""

    def __init__(self, root: Path, monkeypatch: pytest.MonkeyPatch, *, read_only: bool = False) -> None:
        """Put the fakes behind both monitors and build the app."""
        self.stability, self.model, self.settings = FakeStability(Probe(0.0)), FakeModel(Probe(0.0)), FakeSettings()
        ops = {"stability": self.stability, "model": self.model}
        monkeypatch.setattr(monitoring, "build_ops", lambda *_a: ops)
        monkeypatch.setattr(monitoring, "build_settings", lambda *_a: self.settings)
        project = root / "demo-project"
        project.mkdir()
        registry = Registry.load(enabled=["stability", "model-monitoring"])
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self.port = probe.getsockname()[1]
        self.url = f"http://127.0.0.1:{self.port}"
        self.session = Session(TOKEN)
        config = PortalConfig(profile="free", warehouse="wh1", refresh_seconds=30, tables=TABLES)
        self.app = create_portal(
            registry, project=project, config=config, allowed_hosts=(f"127.0.0.1:{self.port}",), session=self.session,
            access=Access(local_author="ana@example.com"), read_only=read_only,
        )  # fmt: skip
        self.server = uvicorn.Server(uvicorn.Config(self.app, host="127.0.0.1", port=self.port, log_level="error"))
        self._thread = threading.Thread(target=self.server.run, daemon=True)

    def link(self) -> str:
        """Return a fresh one-use link."""
        return link(self.session, "127.0.0.1", self.port)

    def start(self) -> Monitoring:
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
def monitored(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Monitoring]:
    """The portal over the fake monitors."""
    started = Monitoring(tmp_path, monkeypatch).start()
    yield started
    started.stop()


@pytest.fixture
def portal(monitored: Monitoring) -> Monitoring:
    """Alias the monitoring portal as the ``portal`` the shared ``page`` fixture signs in to."""
    return monitored


def test_both_panels_are_in_the_navigation_with_their_state_words(page: Page) -> None:
    page.sign_in()
    sections = page.page.locator(".nav-group h2").all_inner_texts()
    assert [s.lower() for s in sections] == ["engineering", "data"]
    states = {
        a.get_attribute("data-panel"): a.locator("[data-state]").inner_text().split()[-1]
        for a in page.page.locator(".nav-group a").all()
    }
    assert states == {"stability": "critical", "model-monitoring": "critical"}
    assert page.page.locator("[data-panel=stability] .count").inner_text() == "1"  # the one red alert
    assert page.console == []


def test_the_stability_overview_opens_a_dataset_with_source_and_cli(page: Page) -> None:
    page.sign_in("#/stability")
    page.page.wait_for_selector("[data-test=status-card]")
    cards = page.page.locator("[data-test=status-card]")
    assert cards.count() == 2
    assert page.page.locator("[data-test=source]").inner_text() == "stability monitoring tables"
    assert page.page.locator("[data-test=cli]").inner_text().startswith("bricksmith app --monitor stability")
    page.shot("portal-stability-overview")
    cards.filter(has_text="orders").click()
    expect(page.page.locator("[data-test=detail-title]")).to_have_text("orders")
    assert page.page.url.endswith("#/stability/orders~series")
    expect(page.page.locator("[data-test=chart] canvas")).to_be_visible()
    page.shot("portal-stability-detail")
    page.page.get_by_role("button", name="← Overview").click()
    page.page.wait_for_selector("[data-test=status-card]")
    assert page.console == []


def test_the_app_styles_stay_inside_the_screen_and_the_shell_keeps_its_own(page: Page) -> None:
    page.sign_in("#/stability")
    page.page.wait_for_selector("[data-test=status-card]")
    shell = page.page.evaluate("getComputedStyle(document.querySelector('.top')).backgroundColor")
    root = page.page.evaluate("getComputedStyle(document.documentElement).getPropertyValue('--series-1')")
    assert root.strip() == ""  # the app's tokens never reach the page's root
    assert page.page.evaluate("getComputedStyle(document.querySelector('.mon')).getPropertyValue('--series-1')").strip()
    page.page.locator("[data-test=theme]").click()
    expect(page.page.locator("[data-monitoring-root]")).to_have_attribute("data-theme", "dark")
    assert page.page.evaluate("getComputedStyle(document.querySelector('.top')).backgroundColor") != shell
    page.shot("portal-stability-dark")
    assert page.console == []


def test_an_alert_is_decided_in_the_portal_and_the_row_is_signed_by_the_portal_user(
    page: Page, monitored: Monitoring
) -> None:
    page.sign_in("#/stability/orders~alerts")
    page.page.wait_for_selector("[data-test=alerts-table]")
    row = page.page.locator(f'[data-test=alerts-table] tr[data-id="{PSI}"]')
    row.locator("input[type=checkbox]").check()
    bar = page.page.locator("[data-test=action-bar]")
    bar.locator("[name=action]").select_option("analysis")
    bar.locator("[name=reason]").fill("looking into it")
    bar.get_by_role("button", name="Save decision").click()
    deadline = time.monotonic() + 5
    while not monitored.stability.decisions and time.monotonic() < deadline:
        time.sleep(0.05)
    [decision] = monitored.stability.decisions
    assert decision["alert_id"] == PSI and decision["action"] == "analysis" and decision["reason"] == "looking into it"
    assert decision["author"] == "ana@example.com"
    page.shot("portal-stability-decided")
    assert page.console == []


def test_the_model_monitoring_screen_lists_versions_and_opens_the_replay_tab(page: Page) -> None:
    page.sign_in("#/model-monitoring")
    page.page.wait_for_selector("[data-test=status-card]")
    assert page.page.locator("[data-panel=model-monitoring][data-test=screen]").count() == 1
    page.page.locator("[data-test=status-card]").filter(has_text="v3").click()
    expect(page.page.locator("[data-test=detail-title]")).to_have_text("churn")
    page.page.get_by_role("tab", name="Replay").click()
    assert page.page.url.endswith("#/model-monitoring/churn~replay")
    page.shot("portal-model-replay")
    assert page.console == []


def test_read_only_refuses_the_decision_and_the_fake_sees_no_write(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    browser: Any,  # noqa: ANN401
) -> None:
    held = Monitoring(tmp_path, monkeypatch, read_only=True).start()
    context = browser.new_context()
    try:
        context.new_page().goto(held.link())
        body = {"name": "orders", "alert_id": PSI, "action": "analysis", "reason": "x"}
        reply = context.request.post(
            f"{held.url}/api/monitoring/stability/action", data=json.dumps(body),
            headers={"content-type": "application/json"},
        )  # fmt: skip
        assert reply.status == 403
        assert held.stability.decisions == []
    finally:
        context.close()
        held.stop()
