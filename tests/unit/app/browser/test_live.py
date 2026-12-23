"""Live mode of the browser harness: the real app over a Free Edition warehouse, driven in Chromium.

The offline tests prove the harness itself. The live tests run only with ``BRICKSMITH_LIVE_PROFILE`` (the explicit
Free profile), ``BRICKSMITH_LIVE_WAREHOUSE`` and ``BRICKSMITH_LIVE_SCOPE``; they write screenshots to
``$BRICKSMITH_SHOTS`` and the timings to ``$BRICKSMITH_SHOTS/timings.json``. Nothing falls back to ``DEFAULT``.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

import pytest

from tests.unit.app.browser.live import REQUIRED, LiveHarness, missing

ENV = {"BRICKSMITH_LIVE_PROFILE": "Free", "BRICKSMITH_LIVE_WAREHOUSE": "w1", "BRICKSMITH_LIVE_SCOPE": "workspace.demo"}


def test_missing_names_every_unset_variable_in_order() -> None:
    assert missing({}) == list(REQUIRED)
    assert missing({**ENV, "BRICKSMITH_LIVE_SCOPE": ""}) == ["BRICKSMITH_LIVE_SCOPE"]
    assert missing(ENV) == []


def test_from_environment_refuses_without_an_explicit_profile() -> None:
    with pytest.raises(ValueError, match="BRICKSMITH_LIVE_PROFILE"):
        LiveHarness.from_environment({k: v for k, v in ENV.items() if k != "BRICKSMITH_LIVE_PROFILE"})


def test_the_command_selects_the_explicit_profile_and_serving() -> None:
    harness = LiveHarness.from_environment(ENV)
    command = harness.command()
    assert command[command.index("--profile") + 1] == "Free"
    assert "--serving" in command
    assert command[command.index("--warehouse") + 1] == "w1"
    assert command[command.index("--scope") + 1] == "workspace.demo"
    assert command[command.index("--settings-table") + 1] == "workspace.demo.monitoring_settings"
    assert command[command.index("--port") + 1] == str(harness.port)


live = pytest.mark.skipif(bool(missing(os.environ)), reason=f"live mode needs {', '.join(REQUIRED)}")


@pytest.fixture(scope="module")
def app() -> Any:  # noqa: ANN401
    """The live app, started once for the module."""
    started = LiveHarness.from_environment().start()
    yield started
    started.stop()


@pytest.fixture(scope="module")
def timings() -> Any:  # noqa: ANN401
    """Collect the timings; write them when the module ends."""
    table: dict[str, float] = {}
    yield table
    target = Path(os.environ.get("BRICKSMITH_SHOTS", "."))
    target.mkdir(parents=True, exist_ok=True)
    (target / "timings.json").write_text(json.dumps(table, indent=2, sort_keys=True))


SHOTS = Path(os.environ.get("BRICKSMITH_SHOTS", "."))


@pytest.fixture(scope="module")
def session(app: LiveHarness) -> Any:  # noqa: ANN401, ARG001 - the app must be up first
    """One Chromium page for the module: console errors and the ``/api`` requests are collected."""
    sync_api = pytest.importorskip("playwright.sync_api")
    SHOTS.mkdir(parents=True, exist_ok=True)
    with sync_api.sync_playwright() as driver:
        browser = driver.chromium.launch()
        page = browser.new_page(viewport={"width": 1280, "height": 900})
        state: dict[str, Any] = {"page": page, "errors": [], "api": []}
        page.on("console", lambda m: state["errors"].append(m.text) if m.type == "error" else None)
        page.on("pageerror", lambda e: state["errors"].append(str(e)))
        page.on("request", lambda r: state["api"].append(r.url) if "/api/" in r.url else None)
        yield state
        browser.close()


def _slug(href: str) -> str:
    return href.strip("/#").replace("/", "_").replace(".", "_")


@live
def test_overview_then_every_tab_of_every_entity_renders_without_a_console_error(
    app: LiveHarness, session: dict[str, Any], timings: dict[str, float]
) -> None:
    page = session["page"]
    for label in ("cold", "warm"):
        started = time.perf_counter()
        page.goto(app.url)
        page.wait_for_selector("[data-test=status-card]", timeout=120_000)
        timings[f"overview_{label}_s"] = round(time.perf_counter() - started, 3)
    page.screenshot(path=str(SHOTS / "overview.png"), full_page=True)
    cards = page.locator("[data-test=status-card]").count()
    assert cards, "the overview shows no entity"
    session["hashes"] = []
    for index in range(cards):
        page.goto(app.url)
        page.wait_for_selector("[data-test=status-card]")
        session["api"].clear()
        started = time.perf_counter()
        page.locator("[data-test=status-card]").nth(index).click()
        page.locator("[data-test=open-detail]").click()
        page.wait_for_selector("[data-test=detail]", timeout=120_000)
        page.wait_for_selector("[data-test=panel-series] canvas, [data-test=panel-series] .empty", timeout=120_000)
        slug = _slug(page.evaluate("location.hash"))
        session["hashes"].append(page.evaluate("location.hash"))
        timings[f"detail_{slug}_cold_or_first_s"] = round(time.perf_counter() - started, 3)
        timings[f"detail_{slug}_api_reads"] = float(len(session["api"]))
        for tab in page.locator("[role=tab]").evaluate_all("els => els.map(e => e.id)"):
            page.click(f"#{tab}")
            page.wait_for_selector(f"[data-test=panel-{tab.removeprefix('tab-')}]")
            page.wait_for_timeout(800)
            page.screenshot(path=str(SHOTS / f"{slug}_{tab}.png"), full_page=True)
        page.goto(app.url)
        page.wait_for_selector("[data-test=status-card]")
        started = time.perf_counter()
        page.locator("[data-test=status-card]").nth(index).click()
        page.locator("[data-test=open-detail]").click()
        page.wait_for_selector("[data-test=detail]", timeout=120_000)
        page.wait_for_selector("[data-test=panel-series] canvas, [data-test=panel-series] .empty", timeout=120_000)
        timings[f"detail_{slug}_warm_s"] = round(time.perf_counter() - started, 3)
    assert not session["errors"], session["errors"]


@live
def test_charts_views_and_a_filtered_bulk_decision(
    session: dict[str, Any], app: LiveHarness, timings: dict[str, float]
) -> None:
    page = session["page"]
    page.goto(app.url)
    page.wait_for_selector("[data-test=status-card]")
    page.locator("[data-test=status-card]").filter(has_text="sales_monthly").click()
    page.locator("[data-test=open-detail]").click()
    page.wait_for_selector("[data-test=panel-series]", timeout=120_000)
    # the default metric of the first column has no point on the demo data: pick one that does
    metrics = page.locator("[data-test=filter-metric]")
    metrics.locator("summary").click()
    metrics.get_by_label("mean", exact=True).check()
    metrics.get_by_label("duplicate_key_rate", exact=True).uncheck()
    page.wait_for_selector("[data-test=panel-series] canvas", timeout=120_000)
    for view in ("heatmap", "periods", "series"):
        page.locator(f"[data-test=view-{view}]").click()
        page.wait_for_selector("[data-test=chart] canvas, [data-test=heatmap] canvas, [data-test=periods] canvas")
        page.wait_for_timeout(500)
        page.screenshot(path=str(SHOTS / f"charts_{view}.png"), full_page=True)
    page.click("#tab-alerts")
    page.wait_for_selector("[data-test=alerts-table]")
    page.locator("[data-test=filter-severity]").select_option(index=1)
    page.wait_for_timeout(300)
    page.screenshot(path=str(SHOTS / "alerts_filtered.png"), full_page=True)
    page.locator("[data-test=select-all]").click()
    bar = page.locator("[data-test=action-bar]")
    bar.wait_for()
    bar.locator("[name=reason]").fill("live proof: synthetic demo data")
    page.screenshot(path=str(SHOTS / "alerts_bulk_ready.png"), full_page=True)
    started = time.perf_counter()
    bar.get_by_role("button", name="Save decision").click()
    page.wait_for_timeout(100)
    page.wait_for_selector("[data-test=action-bar] [name=reason]:not([value])", timeout=60_000, state="attached")
    timings["bulk_decision_52_alerts_s"] = round(time.perf_counter() - started, 3)
    page.screenshot(path=str(SHOTS / "alerts_after_decision.png"), full_page=True)
    assert not session["errors"], session["errors"]


@live
def test_a_mark_and_a_settings_preview(session: dict[str, Any], app: LiveHarness) -> None:
    page = session["page"]
    page.goto(app.url)
    page.wait_for_selector("[data-test=status-card]")
    page.locator("[data-test=status-card]").filter(has_text="customer_activity").click()
    page.locator("[data-test=open-detail]").click()
    page.wait_for_selector("[data-test=detail]")
    page.click("#tab-marks")
    form = page.locator("[data-test=mark-form]")
    form.wait_for()
    form.locator("[name=period]").fill("2026-09")
    form.locator("[name=mark]").select_option("accepted")
    form.locator("[name=reason]").fill("live proof: synthetic demo data")
    form.get_by_role("button", name="Save mark").click()
    page.wait_for_selector("[data-test=marks-table] tbody tr", timeout=60_000)
    page.screenshot(path=str(SHOTS / "mark_saved.png"), full_page=True)
    page.goto(app.url)
    page.wait_for_selector("[data-test=status-card]")
    page.locator("[data-test=status-card]").filter(has_text="credit_risk").click()
    page.locator("[data-test=open-detail]").click()
    page.wait_for_selector("[data-test=detail]")
    page.click("#tab-settings")
    settings = page.locator("[data-test=settings-form]")
    settings.wait_for()
    settings.locator("[name=kind]").select_option("limits")
    settings.locator("[name=key]").fill("psi")
    settings.locator("[data-field=green]").fill("0.05")
    settings.locator("[data-field=red]").fill("0.08")
    settings.locator("[name=reason]").fill("live proof: preview only")
    settings.get_by_role("button", name="Preview").click()
    page.wait_for_selector("[data-test=settings-preview] [data-test=preview-direction]", timeout=120_000)
    page.wait_for_timeout(800)
    page.screenshot(path=str(SHOTS / "settings_preview.png"), full_page=True)
    assert not session["errors"], session["errors"]
