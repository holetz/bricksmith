"""Fixtures of the offline browser harness: one Chromium per session, one app and one page per test."""

from __future__ import annotations

import json
import os
from typing import TYPE_CHECKING, Any

import pytest

from tests.unit.app.browser.harness import Harness

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

playwright_sync = pytest.importorskip("playwright.sync_api", reason="playwright is not installed (dev group)")


@pytest.fixture(scope="module")
def browser() -> Iterator[Any]:
    """Launch Chromium once per module (its event loop must not outlive it); skip with the reason when it cannot."""
    with playwright_sync.sync_playwright() as driver:
        try:
            chromium = driver.chromium.launch()
        except playwright_sync.Error as error:
            reason = str(error).splitlines()[0]
            pytest.skip(f"Playwright's Chromium is not available ({reason}); run `playwright install chromium`")
        yield chromium
        chromium.close()


@pytest.fixture
def harness() -> Iterator[Harness]:
    """The app over fake operations, on its own port."""
    started = Harness().start()
    yield started
    started.stop()


class Session:
    """A page with its console and its requests recorded, for one test."""

    def __init__(self, context: Any, harness: Harness, shots: Path) -> None:  # noqa: ANN401
        """Listen to the console, the page errors and the requests."""
        self.context, self.page, self.harness, self.shots = context, context.new_page(), harness, shots
        page = self.page
        self.console: list[str] = []
        self.posts: list[tuple[str, str]] = []
        page.on(
            "console", lambda m: self.console.append(f"{m.type}: {m.text}") if m.type in ("error", "warning") else None
        )
        page.on("pageerror", lambda e: self.console.append(f"pageerror: {e}"))
        page.on("request", lambda r: self.posts.append((r.url, r.post_data or "")) if r.method == "POST" else None)

    def sent(self, path: str) -> list[dict[str, Any]]:
        """Return the JSON bodies the page posted to ``path``, oldest first."""
        return [json.loads(body) for url, body in self.posts if url.endswith(path)]

    def shot(self, name: str) -> None:
        """Save a screenshot under the test's temporary directory (an artefact, never an assertion)."""
        self.page.screenshot(path=str(self.shots / f"{name}.png"), full_page=True)


@pytest.fixture
def session(browser: Any, harness: Harness, tmp_path: Path) -> Iterator[Session]:  # noqa: ANN401
    """A fresh browser context on the harness; screenshots go to ``tmp_path`` (or ``$BRICKSMITH_SHOTS``)."""
    context = browser.new_context(
        viewport={"width": 1280, "height": 900}, extra_http_headers={"x-forwarded-email": "ana@example.com"}
    )
    shots = tmp_path
    if os.environ.get("BRICKSMITH_SHOTS"):
        shots = tmp_path.__class__(os.environ["BRICKSMITH_SHOTS"])
        shots.mkdir(parents=True, exist_ok=True)
    yield Session(context, harness, shots)
    context.close()
