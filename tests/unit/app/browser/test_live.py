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


@live
def test_every_tab_of_every_entity_renders_without_a_console_error(app: LiveHarness, timings: dict[str, float]) -> None:
    sync_api = pytest.importorskip("playwright.sync_api")
    shots = Path(os.environ.get("BRICKSMITH_SHOTS", "."))
    shots.mkdir(parents=True, exist_ok=True)
    with sync_api.sync_playwright() as driver:
        browser = driver.chromium.launch()
        page = browser.new_page(viewport={"width": 1280, "height": 900})
        errors: list[str] = []
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
        page.on("pageerror", lambda e: errors.append(str(e)))
        for label in ("cold", "warm"):
            started = time.perf_counter()
            page.goto(app.url)
            page.wait_for_selector("[data-test=status-card]", timeout=120_000)
            timings[f"overview_{label}_s"] = round(time.perf_counter() - started, 3)
        page.screenshot(path=str(shots / "overview.png"), full_page=True)
        entities = page.locator("[data-test=status-card] a").evaluate_all("els => els.map(e => e.getAttribute('href'))")
        assert entities, "the overview shows no entity"
        for index, href in enumerate(dict.fromkeys(entities)):
            for label in ("cold", "warm") if index == 0 else ("warm",):
                started = time.perf_counter()
                page.goto(app.url + "/" + href.lstrip("/"))
                page.wait_for_selector("[data-test=detail]", timeout=120_000)
                timings[f"detail_{href.strip('/#').replace('/', '_')}_{label}_s"] = round(
                    time.perf_counter() - started, 3
                )
            for tab in page.locator("[role=tab]").evaluate_all("els => els.map(e => e.id)"):
                page.click(f"#{tab}")
                page.wait_for_selector(f"[data-test=panel-{tab.removeprefix('tab-')}]")
                page.screenshot(path=str(shots / f"{href.strip('/#').replace('/', '_')}_{tab}.png"), full_page=True)
        browser.close()
    assert not errors, errors
