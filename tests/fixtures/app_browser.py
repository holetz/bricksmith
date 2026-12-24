"""Fixtures of the offline browser harness: one Chromium per session, one app and one page per test.

:meth:`Session.open` is how a test opens the page. ``main.js`` renders synchronously before the ``load`` event that
``goto`` waits for, so an empty ``#root`` at that moment means the module graph never ran: a failed module request is
not retried by the browser and no later wait can see a render. A transport failure of static assets alone is navigated
once more with a :class:`~tests.fixtures.browser_session.FirstRenderRetried` warning naming them; anything else fails at
once with the evidence.
"""

from __future__ import annotations

import json
import os
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

import pytest

from tests.fixtures import browser_session
from tests.fixtures.browser_session import RecordedSession
from tests.unit import browser_gate
from tests.unit.app.browser.harness import Harness

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

playwright_sync = pytest.importorskip("playwright.sync_api", reason="playwright is not installed (dev group)")


@pytest.fixture(scope="module")
def browser() -> Iterator[Any]:
    """Launch Chromium once per module (its event loop must not outlive it); skip or fail if it cannot."""
    with playwright_sync.sync_playwright() as driver:
        chromium = browser_gate.launch(driver, playwright_sync.Error)
        yield chromium
        chromium.close()


@pytest.fixture
def harness() -> Iterator[Harness]:
    """The app over fake operations, on its own port."""
    started = Harness().start()
    yield started
    started.stop()


class Session(RecordedSession):
    """A page with its console and its requests recorded, for one test."""

    def __init__(self, context: Any, harness: Harness, shots: Path) -> None:  # noqa: ANN401
        """Record what :class:`RecordedSession` does and the bodies the page posts."""
        super().__init__(context)
        self.harness, self.shots = harness, shots
        self.posts: list[tuple[str, str]] = []
        self.page.on("request", lambda r: self.posts.append((r.url, r.post_data or "")) if r.method == "POST" else None)

    def open(self, url: str) -> None:
        """Navigate to ``url`` and return once the page rendered; retry once a render lost to transport."""
        self._console.clear()
        self._noted = 0
        self.failed.clear()
        self.refused.clear()

        def go(attempt: int) -> None:
            if attempt:
                self.page.reload()  # a goto to the same URL with a hash would not load the document again
            else:
                self.page.goto(url)

        def transport(failed: str, error: str) -> bool:
            return urlsplit(failed).path.startswith("/static/") or error == browser_session.NETWORK_CHANGED

        self.load(url, go, rendered="#root > *", transport=transport)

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
