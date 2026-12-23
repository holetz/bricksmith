"""The Genie screen in Chromium over a fake Genie API: the spaces table, then one space's messages and a triage."""

from __future__ import annotations

import socket
import threading
from typing import TYPE_CHECKING

import pytest
import uvicorn
from playwright.sync_api import expect

from bricksmith.portal.config import PortalConfig
from bricksmith.portal.panels.genie import Genie
from bricksmith.portal.registry import Registry
from bricksmith.portal.server import create_portal
from bricksmith.portal.session import Session
from tests.unit.portal.browser.harness import TOKEN, Harness, Point
from tests.unit.portal.test_portal_genie import FakeApi, FakeWork

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from tests.fixtures.portal_browser import Page


class GenieHarness(Harness):
    """The portal with only the Genie panel, over fakes and a triage log in the test's directory."""

    def __init__(self, root: Path) -> None:
        project = root / "demo-project"
        project.mkdir()
        self.work = FakeWork()
        panel = Genie(api=FakeApi(), work=self.work)
        registry = Registry.load(builtins=(), plugins=[Point(panel)])
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self.port = probe.getsockname()[1]
        self.url = f"http://127.0.0.1:{self.port}"
        self.session = Session(TOKEN)
        hosts = (f"127.0.0.1:{self.port}", f"localhost:{self.port}")
        tables = {"genie": {"triage_path": str(root / "triage.jsonl")}}
        config = PortalConfig(profile="bricksmith-free", refresh_seconds=600, tables=tables)
        self.app = create_portal(registry, project=project, config=config, allowed_hosts=hosts, session=self.session)
        self.server = uvicorn.Server(uvicorn.Config(self.app, host="127.0.0.1", port=self.port, log_level="error"))
        self._thread = threading.Thread(target=self.server.run, daemon=True)


PORTAL_FIXTURE = "genie_portal"  # the portal the shared ``page`` fixture signs in to


@pytest.fixture
def genie_portal(tmp_path: Path) -> Iterator[GenieHarness]:
    started = GenieHarness(tmp_path).start()
    yield started  # type: ignore[misc]
    started.stop()


def test_the_spaces_table_leads_to_the_conversations_of_the_chosen_space(page: Page) -> None:
    page.sign_in("#/genie")
    page.page.wait_for_selector("[data-test=space][data-id=s1]")
    expect(page.page.locator("[data-test=detail]")).to_contain_text("c.s.orders", use_inner_text=True)
    page.shot("genie-spaces")
    page.page.click("[data-test=open-conversations]")
    page.page.wait_for_selector("[data-test=message]")
    assert page.page.url.endswith("#/genie/conversations")
    assert not page.console


def test_a_message_waits_until_it_is_triaged(page: Page, genie_portal: GenieHarness) -> None:
    page.sign_in("#/genie/conversations")
    rows = page.page.locator("[data-test=message]")
    expect(rows).to_have_count(2)  # the failed one and the one with negative feedback
    filters = page.page.locator("[data-test=filter] button")
    expect(filters).to_contain_text(["To triage · 2", "Failed · 1", "Negative feedback · 1"], use_inner_text=True)
    expect(page.page.locator("[data-test=failed]")).to_contain_text("boom", use_inner_text=True)
    page.shot("genie-conversations")
    page.page.select_option("[data-test=triage-class]", "join")
    page.page.select_option("[data-test=triage-decision]", "fix")
    page.page.click("[data-test=triage-save]")
    expect(page.page.locator("[data-test=triage-notice]")).to_contain_text("spec #321", use_inner_text=True)
    expect(rows).to_have_count(1)
    expect(page.page.locator("[data-test=triaged]")).to_contain_text("join → fix", use_inner_text=True)
    assert genie_portal.work.captured[0][0] == "Genie fix: margin?"
    assert not page.console
