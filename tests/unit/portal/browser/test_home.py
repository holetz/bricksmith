"""The Home screen in Chromium over fake panels: figures, the queue, filters, a primary action, read-only."""

# ruff: noqa: ARG002 - the fakes keep the panel signatures

from __future__ import annotations

import socket
import threading
from typing import TYPE_CHECKING, Any

import pytest
import uvicorn
from playwright.sync_api import expect

from bricksmith.portal.config import PortalConfig
from bricksmith.portal.panel import Action, InboxItem, Panel, PortalContext, Summary
from bricksmith.portal.panels.home import PANEL as HOME
from bricksmith.portal.registry import Registry
from bricksmith.portal.server import create_portal
from bricksmith.portal.session import Session
from tests.fixtures.portal_browser import Page, new_context
from tests.unit.portal.browser.harness import TOKEN, Harness, Point, Warehouse

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path


class Approvals(Panel):
    """Specs waiting for an approver, with ``approve`` as the primary action."""

    id, title, section, order, source = "approvals", "Approvals", "work", 10, "fake store"

    def __init__(self) -> None:
        self.approved: list[Any] = []

    def summary(self, ctx: PortalContext) -> Summary:
        return Summary("attention", 1, "one spec to approve", self.source)

    def inbox(self, ctx: PortalContext) -> list[InboxItem]:
        action = {"label": "Approve", "write": "approve", "body": {"spec": "7"}}
        return [
            InboxItem(
                "approvals",
                "spec-7",
                "#7 Ready spec",
                "attention",
                "#/approvals",
                "2026-02-01",
                "approval",
                "approver",
                action,
            )
        ]

    def writes(self) -> dict[str, Action]:
        return {
            "approve": Action(lambda _ctx, body: self.approved.append(body["spec"]) or {"ok": True}, role="approver")
        }


class Alerts(Panel):
    """A critical alert and a failed run, neither with an action."""

    id, title, section, order, source = "alerts", "Alerts", "data", 10, "fake monitor"

    def summary(self, ctx: PortalContext) -> Summary:
        return Summary("critical", 2, "a critical alert", self.source)

    def inbox(self, ctx: PortalContext) -> list[InboxItem]:
        return [
            InboxItem("alerts", "a1", "Load is late", "critical", "#/alerts", "2026-03-01", "alert"),
            InboxItem("alerts", "r1", "Nightly failed", "attention", "#/alerts", "2026-04-01", "failed-run"),
        ]


class HomeHarness(Harness):
    """The portal with the home panel over fakes; ``read_only`` makes every write refuse."""

    def __init__(self, root: Path, *, read_only: bool = False) -> None:
        self.approvals = Approvals()
        project = root / "demo-project"
        project.mkdir(exist_ok=True)
        plugins = [Point(HOME), Point(self.approvals), Point(Alerts()), Point(Warehouse())]
        registry = Registry.load(builtins=(), plugins=plugins)
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self.port = probe.getsockname()[1]
        self.url = f"http://127.0.0.1:{self.port}"
        self.session = Session(TOKEN)
        hosts = (f"127.0.0.1:{self.port}", f"localhost:{self.port}")
        self.app = create_portal(
            registry, project=project, config=PortalConfig(refresh_seconds=600), allowed_hosts=hosts,
            session=self.session, read_only=read_only,
        )  # fmt: skip
        self.server = uvicorn.Server(uvicorn.Config(self.app, host="127.0.0.1", port=self.port, log_level="error"))
        self._thread = threading.Thread(target=self.server.run, daemon=True)


PORTAL_FIXTURE = "home_portal"  # the portal the shared ``page`` fixture signs in to


@pytest.fixture
def home_portal(tmp_path: Path) -> Iterator[HomeHarness]:
    started = HomeHarness(tmp_path).start()
    yield started  # type: ignore[misc]
    started.stop()


def test_home_is_the_default_screen_with_a_card_per_panel_and_the_merged_queue(page: Page) -> None:
    page.sign_in()
    expect(page.page.locator("[data-test=home] [data-card]")).to_have_count(3)
    expect(page.page.locator("[data-test=screen]")).to_have_attribute("data-panel", "home")
    cards = {c.get_attribute("data-card"): c.inner_text() for c in page.page.locator("[data-card]").all()}
    assert sorted(cards) == ["alerts", "approvals", "warehouse"]  # home itself has no card
    assert "critical" in cards["alerts"]
    assert "fake monitor" in cards["alerts"]
    assert "Unavailable: no warehouse configured" in cards["warehouse"]
    assert "unknown" in cards["warehouse"]
    expect(page.page.locator("[data-test=queue] li")).to_have_count(3)
    order = [i.get_attribute("data-item") for i in page.page.locator("[data-test=queue] li").all()]
    assert order == ["a1", "spec-7", "r1"]  # critical first, then attention by age
    assert [c.get_attribute("data-card") for c in page.page.locator("[data-card]").all()][:2] == ["alerts", "approvals"]
    expect(page.page.locator("[data-test=greeting-line]")).to_contain_text("3 items wait for you")
    expect(page.page.locator("[data-item=a1] [data-test=item-open]")).to_have_attribute("href", "#/alerts")
    expect(page.page.locator("[data-test=failures] li")).to_have_attribute("data-item", "r1")
    expect(page.page.locator("[data-item=a1] a.title")).to_have_attribute("href", "#/alerts")
    page.shot("home")
    assert page.console == []


def test_the_queue_filters_by_panel_and_by_role(page: Page) -> None:
    page.sign_in()
    items = page.page.locator("[data-test=queue] li")
    expect(items).to_have_count(3)
    page.page.select_option("[data-test=filter-panel]", "alerts")
    expect(items).to_have_count(2)
    assert [i.get_attribute("data-item") for i in items.all()] == ["a1", "r1"]
    page.page.select_option("[data-test=filter-panel]", "")
    page.page.click("[data-test=filter-role] [data-value=approver]")
    expect(items).to_have_count(1)
    expect(items).to_have_attribute("data-item", "spec-7")
    expect(page.page.locator("[data-test=queue-count]")).to_have_text("1 of 3 waiting")
    page.page.select_option("[data-test=filter-panel]", "alerts")
    page.page.wait_for_selector("[data-test=queue] [data-test=empty]")
    assert page.console == []


def test_an_item_with_a_primary_action_runs_it(page: Page) -> None:
    page.sign_in()
    page.page.wait_for_selector("[data-item=spec-7] [data-test=item-action]")
    expect(page.page.locator("[data-item=a1] [data-test=item-action]")).to_have_count(0)
    with page.page.expect_response(lambda r: r.url.endswith("/api/panels/approvals/approve")) as answered:
        page.page.click("[data-item=spec-7] [data-test=item-action]")
    assert answered.value.ok
    portal: Any = page.portal
    assert portal.approvals.approved == ["7"]
    assert page.console == []


def test_a_read_only_portal_disables_the_action(browser: Any, tmp_path: Path) -> None:  # noqa: ANN401
    started = HomeHarness(tmp_path, read_only=True).start()
    context = new_context(browser)
    try:
        page = Page(context, started, tmp_path)
        page.sign_in()
        expect(page.page.locator("[data-item=spec-7] [data-test=item-action]")).to_be_disabled()
    finally:
        context.close()
        started.stop()
