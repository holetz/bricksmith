"""Fixtures of the portal's offline browser tests: one Chromium per module, one portal and one page per test."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING, Any

import pytest

from tests.unit.portal.browser.harness import Harness

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

playwright_sync = pytest.importorskip("playwright.sync_api", reason="playwright is not installed (dev group)")


@pytest.fixture(scope="module")
def browser() -> Iterator[Any]:
    """Launch Chromium once per module; skip with the reason when it cannot."""
    with playwright_sync.sync_playwright() as driver:
        try:
            chromium = driver.chromium.launch()
        except playwright_sync.Error as error:
            reason = str(error).splitlines()[0]
            pytest.skip(f"Playwright's Chromium is not available ({reason}); run `playwright install chromium`")
        yield chromium
        chromium.close()


@pytest.fixture
def portal(tmp_path: Path) -> Iterator[Harness]:
    """The portal over the fakes, on its own port."""
    started = Harness(tmp_path).start()
    yield started
    started.stop()


class Page:
    """A page with its console errors recorded, signed in through a one-use link."""

    def __init__(self, context: Any, portal: Harness, shots: Path) -> None:  # noqa: ANN401
        """Listen to the console and the page errors."""
        self.context, self.page, self.portal, self.shots = context, context.new_page(), portal, shots
        self.console: list[str] = []
        self.page.on(
            "console", lambda m: self.console.append(f"{m.type}: {m.text}") if m.type in ("error", "warning") else None
        )
        self.page.on("pageerror", lambda e: self.console.append(f"pageerror: {e}"))

    def sign_in(self, route: str = "") -> None:
        """Open a fresh link (the meta refresh lands on ``/``), then go to ``route`` and wait for the shell."""
        self.page.goto(self.portal.link())
        self.page.wait_for_url(f"{self.portal.url}/")
        if route:
            self.page.goto(f"{self.portal.url}/{route}")
        self.page.wait_for_selector("[data-test=screen]")

    def shot(self, name: str) -> None:
        """Save a screenshot (an artefact, never an assertion)."""
        self.page.screenshot(path=str(self.shots / f"{name}.png"), full_page=True)


@pytest.fixture
def page(browser: Any, portal: Harness, tmp_path: Path) -> Iterator[Page]:  # noqa: ANN401
    """A fresh browser context on the portal; screenshots go to ``tmp_path`` (or ``$BRICKSMITH_SHOTS``)."""
    context = browser.new_context(viewport={"width": 1280, "height": 860})
    shots = tmp_path
    if os.environ.get("BRICKSMITH_SHOTS"):
        shots = tmp_path.__class__(os.environ["BRICKSMITH_SHOTS"])
        shots.mkdir(parents=True, exist_ok=True)
    yield Page(context, portal, shots)
    context.close()
