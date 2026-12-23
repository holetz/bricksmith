"""The Models screen in Chromium over a fake registry: list, detail, a review captured, no console error."""

from __future__ import annotations

import re
import socket
import threading
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest
import uvicorn
from playwright.sync_api import expect

from bricksmith.mlops.store import ModelStore
from bricksmith.portal.config import PortalConfig
from bricksmith.portal.models import StoreRegistry
from bricksmith.portal.panels.models import Models, _monitoring_states
from bricksmith.portal.registry import Registry
from bricksmith.portal.server import create_portal
from bricksmith.portal.session import Session
from tests.unit.portal.browser.harness import TOKEN, Harness
from tests.unit.portal.test_portal_models import CHURN, SCOPE, FakeWork, fake_client

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from playwright.sync_api import Route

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
        self.panel = panel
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
    expect(row).to_contain_text("v3", use_inner_text=True)  # the Latest column
    expect(page.page.locator("[data-test=detail]")).to_contain_text("3 versions", use_inner_text=True)
    expect(page.page.locator("[data-test=version][data-version='2']")).to_contain_text(
        "promote (champion)", use_inner_text=True
    )
    history = page.page.locator("[data-test=history]").inner_text()
    assert "champion: v1 → v2" in history
    assert "challenger: no move read" in history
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
    expect(page.page.locator("[data-test=table]")).to_contain_text("No model matches this filter.", use_inner_text=True)
    assert page.console == []


def test_a_truncated_listing_leaves_no_count_looking_exact(page: Page, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("bricksmith.portal.models.MAX_MODELS", 1)
    page.sign_in("#/models")
    page.page.wait_for_selector("[data-test=model]")
    figures = page.page.locator("[data-test=figures]")
    expect(figures).to_contain_text("at least 1", use_inner_text=True)
    expect(figures).not_to_contain_text("critical monitoring", use_inner_text=True)
    expect(page.page.locator("[data-test=filter] button[data-value=all]")).to_have_text(
        "All · at least 1", use_inner_text=True
    )
    expect(page.page.locator("[data-test=filter] button[data-value=critical]")).to_have_text(
        "Critical", use_inner_text=True
    )
    expect(figures).to_contain_text("Versions of these models\nat least 3", use_inner_text=True)
    expect(figures).to_contain_text("Models needing attention\nat least 1", use_inner_text=True)
    screen = page.page.locator("[data-test=models]")
    expect(screen).to_contain_text("1 model listed from", use_inner_text=True)
    expect(screen).to_contain_text("listing truncated: narrow the scopes.", use_inner_text=True)
    page.page.click("[data-test=filter] button[data-value=ok]")
    expect(screen).to_contain_text("No listed model matches this filter.", use_inner_text=True)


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


def test_a_refused_mode_read_is_shown_where_the_review_would_be(page: Page) -> None:
    page.sign_in("#/models")
    _refuse_the_screens_read(page)
    detail = page.page.locator("[data-test=detail]")
    expect(detail.locator("[data-test=error]")).to_contain_text("source down", use_inner_text=True)
    page.page.unroute("**/api/panels")
    detail.locator("[data-test=error] button").click()
    expect(detail.locator("[data-test=review-open]")).to_be_visible()


@pytest.mark.parametrize(
    ("truncated", "text"), [(False, "No registered models in the configured scopes."), (True, "No listed model")]
)
def test_a_failed_or_empty_listing_shows_no_count(page: Page, *, truncated: bool, text: str) -> None:
    pattern = "**/api/panels/models/list"
    page.page.route(pattern, lambda r: r.fulfill(status=503, json={"error": "source down"}))
    page.sign_in("#/models")
    screen = page.page.locator("[data-test=models]")
    expect(screen.locator("[data-test=error]")).to_contain_text("source down", use_inner_text=True)
    expect(screen.locator("[data-test=figures]")).to_have_count(0)
    empty = {"models": [], "truncated": truncated, "scopes": [SCOPE], "monitoring": False}
    page.page.unroute(pattern)
    page.page.route(pattern, lambda r: r.fulfill(json=empty))
    screen.locator("[data-test=error] button").click()
    expect(screen).to_contain_text(text, use_inner_text=True)
    expect(screen.locator("[data-test=figures] .kpi")).to_have_count(0)


def test_a_failed_detail_read_keeps_the_table_and_says_so(page: Page) -> None:
    page.page.route("**/api/panels/models/detail?*", lambda r: r.fulfill(status=503, json={"error": "source down"}))
    page.sign_in("#/models")
    detail = page.page.locator("[data-test=detail]")
    expect(detail.locator("[data-test=error]")).to_contain_text("source down", use_inner_text=True)
    expect(detail.locator("[data-test=versions]")).to_have_count(0)
    expect(page.page.locator("[data-test=model]")).to_have_count(2)


def test_a_model_no_rule_judged_reads_unknown_never_ok(
    page: Page, models_portal: ModelsHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    rows = [
        {"model": name, "model_version": 1, "monitoring_period": "2026-11", "light": light, "errors": 0}
        for name, light in (("churn", "no_rule"), ("ltv", ""))
    ]
    monkeypatch.setattr("bricksmith.portal.monitoring.unavailable", lambda *_a, **_k: None)
    monkeypatch.setattr("bricksmith.portal.monitoring.operations", lambda *_a: SimpleNamespace(status=lambda: rows))
    monkeypatch.setattr(models_portal.panel, "_states", _monitoring_states)
    page.sign_in("#/models")
    table = page.page.locator("[data-test=model]")
    expect(table).to_have_count(2)
    expect(table).to_contain_text(["unknown", "unknown"], use_inner_text=True)
    expect(page.page.locator("[data-test=filter] button")).to_have_text(
        ["All · 2", "Critical", "Attention", "OK", "Unknown · 2"], use_inner_text=True
    )
    figures = page.page.locator("[data-test=figures]")
    expect(figures).to_contain_text("Registered models\n2", use_inner_text=True)
    expect(figures).not_to_contain_text("monitoring", use_inner_text=True)
    expect(figures).not_to_contain_text("attention", use_inner_text=True)
    expect(page.page.locator("[data-test=unjudged]")).to_contain_text("2 of 2 models", use_inner_text=True)
    page.expect_nav_states({"models": "unknown"})


def test_an_empty_filter_says_unjudged_models_may_belong_there(page: Page, models_portal: ModelsHarness) -> None:
    models_portal.panel._states = lambda _ctx: {"churn": "unknown", "ltv": "unknown"}  # noqa: SLF001 - the fake's seam
    page.sign_in("#/models")
    table = page.page.locator("[data-test=table]")
    for word in ("critical", "attention", "ok"):
        page.page.click(f"[data-test=filter] button[data-value={word}]")
        expect(page.page.locator("[data-test=model]")).to_have_count(0)
        expect(table).to_contain_text(
            "No model matches this filter. 2 models with no judged monitoring state may belong here.",
            use_inner_text=True,
        )


def test_a_filter_never_stays_on_without_its_control(page: Page, models_portal: ModelsHarness) -> None:
    page.sign_in("#/models")
    page.page.click("[data-test=filter] button[data-value=ok]")
    expect(page.page.locator("[data-test=model]")).to_have_count(0)
    models_portal.panel._states = lambda _ctx: None  # noqa: SLF001 - monitoring stops answering
    page.page.click("[data-test=refresh]")
    expect(page.page.locator("[data-test=filter]")).to_have_count(0)
    expect(page.page.locator("[data-test=model]")).to_have_count(2)


def test_a_cut_list_with_no_known_alert_is_unknown(
    page: Page, models_portal: ModelsHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("bricksmith.portal.models.MAX_MODELS", 1)
    models_portal.panel._states = lambda _ctx: {"churn": "ok"}  # noqa: SLF001 - the fake's seam
    page.sign_in("#/models")
    expect(page.page.locator("[data-test=models]")).to_contain_text("listing truncated: narrow the scopes.")
    page.expect_nav_states({"models": "unknown"})
    page.shot("models-cut")
    assert page.console == []
