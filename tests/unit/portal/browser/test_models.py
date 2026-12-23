"""The Models screen in Chromium over a fake registry: list, detail, a review captured, no console error."""

from __future__ import annotations

import re
import socket
import threading
from typing import TYPE_CHECKING, Any

import pytest
import uvicorn
from playwright.sync_api import expect

from bricksmith.mlops.store import ModelStore
from bricksmith.portal.config import PortalConfig
from bricksmith.portal.models import StoreRegistry
from bricksmith.portal.panels.models import Models
from bricksmith.portal.registry import Registry
from bricksmith.portal.server import create_portal
from bricksmith.portal.session import Session
from tests.unit.portal.browser.harness import TOKEN, Harness
from tests.unit.portal.test_portal_models import CHURN, SCOPE, FakeWork, fake_client

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from tests.fixtures.portal_browser import Page


class Point:
    name = "models"

    def __init__(self, panel: Models) -> None:
        self.panel = panel

    def load(self) -> Models:
        return self.panel


class ModelsHarness(Harness):
    """The portal with only the models panel, over an in-memory registry and work source."""

    def __init__(self, root: Path) -> None:
        self.work = FakeWork()
        project = root / "demo-project"
        project.mkdir()
        work: Any = self.work
        panel = Models(StoreRegistry(ModelStore(fake_client())), lambda _ctx: {"churn": "attention"}, lambda _ctx: work)
        registry = Registry.load(builtins=(), plugins=[Point(panel)])  # type: ignore[arg-type]
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self.port = probe.getsockname()[1]
        self.url = f"http://127.0.0.1:{self.port}"
        self.session = Session(TOKEN)
        hosts = (f"127.0.0.1:{self.port}", f"localhost:{self.port}")
        config = PortalConfig(refresh_seconds=600, tables={"models": {"scopes": [SCOPE]}})
        self.app = create_portal(registry, project=project, config=config, allowed_hosts=hosts, session=self.session)
        self.server = uvicorn.Server(uvicorn.Config(self.app, host="127.0.0.1", port=self.port, log_level="error"))
        self._thread = threading.Thread(target=self.server.run, daemon=True)


PORTAL_FIXTURE = "models_portal"  # the portal the shared ``page`` fixture signs in to


@pytest.fixture
def models_portal(tmp_path: Path) -> Iterator[ModelsHarness]:
    started = ModelsHarness(tmp_path).start()
    yield started  # type: ignore[misc]
    started.stop()


def test_list_detail_and_a_review_request(page: Page) -> None:
    page.sign_in("#/models")
    page.page.wait_for_selector("[data-test=model]")
    names = [r.get_attribute("data-name") for r in page.page.locator("[data-test=model]").all()]
    assert names == [CHURN, f"{SCOPE}.ltv"]
    row = page.page.locator(f"[data-test=model][data-name='{CHURN}']")
    expect(row).to_contain_text("champion → v2", use_inner_text=True)
    expect(row).to_contain_text("attention", use_inner_text=True)  # a word beside the glyph, never color alone
    expect(page.page.locator("[data-test=source]")).to_have_text(
        re.compile(r"^Unity Catalog model registry"), use_inner_text=True
    )
    page.shot("models-list")

    row.locator("[data-test=model-open]").click()
    page.page.wait_for_selector("[data-test=version]")
    versions = [v.get_attribute("data-version") for v in page.page.locator("[data-test=version]").all()]
    assert versions == ["3", "2", "1"]
    expect(page.page.locator("[data-test=version][data-version='2']")).to_contain_text(
        "promote (champion)", use_inner_text=True
    )
    history = page.page.locator("[data-test=history]").inner_text()
    assert "champion: v1 → v2" in history
    assert "challenger: no recorded move" in history
    expect(page.page.locator("[data-test=monitoring-link]")).to_have_attribute("href", "#/model-monitoring")

    page.page.click("[data-test=review-open]")
    page.page.fill("[data-test=review-reason]", "drift in June")
    page.page.click("[data-test=review-send]")
    page.page.wait_for_selector("[data-test=review-note]:has-text('spec #301')")
    portal: Any = page.portal
    assert portal.work.calls[0][0] == f"Review model {CHURN}"
    page.shot("models-detail")

    page.page.click("[data-test=model]:has-text('ltv') .row-pick")
    expect(page.page.locator("[data-test=detail]")).to_have_attribute("data-detail", f"{SCOPE}.ltv")
    page.page.click("[data-test=filter] button[data-value=ok]")
    expect(page.page.locator("[data-test=model]")).to_have_count(0)
    assert page.console == []
