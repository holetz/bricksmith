"""Fixtures of the offline browser harness: one Chromium per session, one app and one page per test.

:meth:`Session.open` is how a test opens the page. ``main.js`` renders synchronously before the ``load`` event that
``goto`` waits for, so an empty ``#root`` at that moment means the module graph never ran: a failed module request is
not retried by the browser and no later wait can see a render. A transport failure of static assets alone is navigated
once more with a :class:`FirstRenderRetried` warning naming them; anything else fails at once with the evidence.
"""

from __future__ import annotations

import json
import os
import warnings
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

import pytest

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


NETWORK_CHANGED = "net::ERR_NETWORK_CHANGED"
NETWORK_CHANGED_LINE = f"error: Failed to load resource: {NETWORK_CHANGED}"


class FirstRenderRetried(UserWarning):
    """The first render was lost to a transport failure of static assets and the page was opened once more."""


class TransportErrorIgnored(UserWarning):
    """A console ``ERR_NETWORK_CHANGED`` explained by a failed request was left out of ``Session.console``."""


class Session:
    """A page with its console and its requests recorded, for one test."""

    def __init__(self, context: Any, harness: Harness, shots: Path) -> None:  # noqa: ANN401
        """Listen to the console, the page errors, the requests and the requests that failed."""
        self.context, self.page, self.harness, self.shots = context, context.new_page(), harness, shots
        page = self.page
        self._console: list[str] = []
        self._noted = 0  # how many transport console errors already went into a warning
        self.posts: list[tuple[str, str]] = []
        self.failed: list[tuple[str, str]] = []  # (url, transport error) of every request that got no response
        self.refused: list[tuple[str, int]] = []  # (url, status) of every response with status 400 or more
        page.on(
            "console", lambda m: self._console.append(f"{m.type}: {m.text}") if m.type in ("error", "warning") else None
        )
        page.on("pageerror", lambda e: self._console.append(f"pageerror: {e}"))
        page.on("request", lambda r: self.posts.append((r.url, r.post_data or "")) if r.method == "POST" else None)
        page.on("requestfailed", lambda r: self.failed.append((r.url, r.failure or "")))
        page.on("response", lambda r: self.refused.append((r.url, r.status)) if r.status >= 400 else None)

    @property
    def console(self) -> list[str]:
        """The console errors and warnings, without the ``ERR_NETWORK_CHANGED`` a failed request of the page explains.

        Chromium reports that error when the runner's interfaces change; it is a transport failure, not a behaviour of
        the page. Only the exact console line of :data:`NETWORK_CHANGED_LINE` is left out, one per request that failed
        with :data:`NETWORK_CHANGED`, and a :class:`TransportErrorIgnored` warning names what was left out.
        """
        budget = sum(error == NETWORK_CHANGED for _, error in self.failed)
        kept: list[str] = []
        ignored = 0
        for line in self._console:
            if line == NETWORK_CHANGED_LINE and ignored < budget:
                ignored += 1
            else:
                kept.append(line)
        if ignored > self._noted:
            self._noted = ignored
            warnings.warn(TransportErrorIgnored(f"left out {ignored} x {NETWORK_CHANGED_LINE!r}"), stacklevel=2)
        return kept

    def open(self, url: str) -> None:
        """Navigate to ``url`` and return once the page rendered; retry once a render lost to transport."""
        lost = ""
        for last in (False, True):
            self._console.clear()
            self._noted = 0
            self.failed.clear()
            self.refused.clear()
            if last:
                self.page.reload()  # a goto to the same URL with a hash would not load the document again
            else:
                self.page.goto(url)
            if self.page.locator("#root > *").count():
                return
            self.page.wait_for_load_state("networkidle")  # the failure events reach this side before they are read
            evidence = self._evidence()
            transport = self.failed and all(
                urlsplit(u).path.startswith("/static/") or error == NETWORK_CHANGED for u, error in self.failed
            )
            if last or not transport or self.refused or any(c.startswith("pageerror") for c in self._console):
                pytest.fail(f"the page at {url} did not render ({lost}{evidence})", pytrace=False)
            lost = f"first attempt: {evidence}; again: "
            warnings.warn(FirstRenderRetried(f"opened {url} again: {evidence}"), stacklevel=2)

    def _evidence(self) -> str:
        """The failed requests, the refused responses and the console of the attempt, on one line."""
        failed = [f"{urlsplit(u).path} {error}" for u, error in self.failed]
        refused = [f"{urlsplit(u).path} {status}" for u, status in self.refused]
        return f"failed requests: {failed}; refused responses: {refused}; console: {self._console}"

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
