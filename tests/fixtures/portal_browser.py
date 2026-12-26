"""Fixtures of the portal's offline browser tests: one Chromium per module, one portal and one page per test.

Every test waits on observable state, never on elapsed time: contexts come from :func:`new_context` (animations
reduced, one bounded default timeout for actions and navigations), ``expect`` gets one bounded default timeout, and
:meth:`Page.sign_in` returns once the screen has finished loading. Both timeouts are generous so a loaded machine
is slower, not red; a real regression still fails in seconds, never hangs.
"""

from __future__ import annotations

import os
import re
import threading
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.app.cache import READ_AGAIN
from tests.fixtures import browser_session
from tests.fixtures.browser_session import RecordedSession
from tests.unit import browser_gate
from tests.unit.portal.browser.harness import Harness

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

playwright_sync = pytest.importorskip("playwright.sync_api", reason="playwright is not installed (dev group)")

#: The default timeout of every action, navigation and ``wait_for`` (milliseconds).
ACTION_TIMEOUT_MS = 60_000
#: The default timeout of every ``expect`` assertion (milliseconds).
EXPECT_TIMEOUT_MS = 30_000
#: The screen's own loading state, outside the sample states some screens show on purpose.
LOADING = "[data-test=screen] [data-test=loading]:not([data-sample] *)"

playwright_sync.expect.set_options(timeout=EXPECT_TIMEOUT_MS)


def new_context(browser: Any, **options: Any) -> Any:  # noqa: ANN401 - Playwright's browser and context
    """A browser context with reduced motion and the bounded default timeout (``options`` go to Playwright)."""
    context = browser.new_context(**{"viewport": {"width": 1280, "height": 860}, "reduced_motion": "reduce", **options})
    context.set_default_timeout(ACTION_TIMEOUT_MS)
    return context


def fail_until_asked(
    page: Any,  # noqa: ANN401 - Playwright's page
    pattern: str | re.Pattern[str],
    fail: Callable[[Any], None],
    then: Callable[[Any], None] | None = None,
) -> Callable[[], None]:
    """Answer the reads of ``pattern`` with ``fail`` until a person asks for one again.

    Call the returned function right before the click that asks: the first read that carries a new press goes on to
    ``then`` (the server, when not given), and so does every read after it. The screen's own renewals carry no press,
    so they cannot clear the notice and take its button away before the click.
    """
    failed: set[str] = set()
    armed, asked = threading.Event(), threading.Event()

    def answer(route: Any) -> None:  # noqa: ANN401 - Playwright's route
        press = route.request.headers.get(READ_AGAIN)
        if armed.is_set() and press and press not in failed:
            asked.set()
        if asked.is_set():
            (then or type(route).continue_)(route)
            return
        if press:
            failed.add(press)
        fail(route)

    page.route(pattern, answer)
    return armed.set


@pytest.fixture(autouse=True)
def _no_host_launcher(monkeypatch: pytest.MonkeyPatch) -> None:
    """Hide the developer's ``QUENCHING_CQ`` so no panel launches the host's own work launcher."""
    monkeypatch.delenv("QUENCHING_CQ", raising=False)


@pytest.fixture(scope="module")
def browser() -> Iterator[Any]:
    """Launch Chromium once per module; skip (or fail under the gate) with the reason when it cannot."""
    with playwright_sync.sync_playwright() as driver:
        chromium = browser_gate.launch(driver, playwright_sync.Error)
        yield chromium
        chromium.close()


@pytest.fixture
def portal(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[Any]:
    """The portal the shared ``page`` signs in to: the fixture a module names in ``PORTAL_FIXTURE``, else the fakes."""
    name = getattr(request.module, "PORTAL_FIXTURE", None)
    if name is not None:
        yield request.getfixturevalue(name)
        return
    started = Harness(tmp_path).start()
    yield started
    started.stop()


class Page(RecordedSession):
    """A page with its console errors recorded, signed in through a one-use link."""

    def __init__(self, context: Any, portal: Harness, shots: Path) -> None:  # noqa: ANN401
        """Record what :class:`RecordedSession` does."""
        super().__init__(context)
        self.portal, self.shots = portal, shots

    def sign_in(self, route: str = "") -> None:
        """Open a fresh link (the meta refresh lands on ``/``), go to ``route`` and wait until the screen is ready.

        A load lost to ``ERR_NETWORK_CHANGED`` alone is made once more, with a new link.
        """

        def go(_attempt: int) -> None:
            self.page.goto(self.portal.link())
            self.page.wait_for_url(f"{self.portal.url}/")

        self.load(
            self.portal.url,
            go,
            rendered="#root > .layout",  # the shell's own frame, which replaces the document's loading line
            transport=lambda _url, error: error == browser_session.NETWORK_CHANGED,
            go_errors=(playwright_sync.Error,),
        )
        if route:
            self.page.goto(f"{self.portal.url}/{route}")
        self.ready()

    def ready(self) -> None:
        """Wait for the screen and for its own loading state to end (data, an error or an empty state shows).

        A screen that never gets there fails with what the page did: failed requests, console and visible text.
        """
        try:
            self.page.wait_for_selector("[data-test=screen]")
            playwright_sync.expect(self.page.locator(LOADING)).to_have_count(0)
        except (playwright_sync.TimeoutError, AssertionError) as error:
            msg = (
                f"{error}\nfailed requests: {[f'{u}: {e}' for u, e in self.failed]}\nconsole: {self.console}\n"
                f"page text: {self.page.inner_text('body')[:2000]}"
            )
            raise AssertionError(msg) from error

    def expect_nav_states(self, states: dict[str, str]) -> None:
        """Assert the navigation's panels and each one's state word, waiting while a summary is still loading.

        A summary the server has not computed yet shows ``unknown`` and the shell re-reads it, so each badge is an
        auto-waiting assertion rather than one read of the first answer.
        """
        playwright_sync.expect(self.page.locator(".nav-group a")).to_have_count(len(states))
        for panel, word in states.items():
            badge = self.page.locator(f".nav-group a[data-panel={panel}] [data-state]")
            playwright_sync.expect(badge).to_have_attribute("data-state", word)
            playwright_sync.expect(badge).to_have_text(re.compile(rf"{word}$"))  # the word, never colour alone

    def shot(self, name: str) -> None:
        """Save a screenshot of the whole screen (an artefact, never an assertion).

        The content panel scrolls, not the page, so the viewport grows to the panel's full height for the capture.
        Under ``$BRICKSMITH_SHOTS`` it saves four, ``<name>-<theme>-<width>.png``: both themes, at 980 px and 1440 px.
        """
        size, theme = self.page.viewport_size, self.page.locator("html").get_attribute("data-theme")
        wanted = [(f"{name}.png", theme, size["width"])]
        if os.environ.get("BRICKSMITH_SHOTS"):
            wanted = [(f"{name}-{t}-{w}.png", t, w) for t in ("light", "dark") for w in (980, 1440)]
        for file, dress, width in wanted:
            self.page.evaluate("(t) => t && document.documentElement.setAttribute('data-theme', t)", dress)
            self.page.set_viewport_size({"width": width, "height": 900})
            tall = self.page.evaluate(
                "Math.max(0, ...[...document.querySelectorAll('.content')].map((e) => e.scrollHeight),"
                " ...[...document.querySelectorAll('.nav-scroll')].map((e) => e.scrollHeight - e.clientHeight"
                " + e.parentElement.offsetHeight))"
            )
            self.page.set_viewport_size({"width": width, "height": max(900, tall + 60)})
            self.page.screenshot(path=str(self.shots / file))
        self.page.evaluate("(t) => t && document.documentElement.setAttribute('data-theme', t)", theme)
        self.page.set_viewport_size(size)


@pytest.fixture
def page(browser: Any, portal: Any, tmp_path: Path) -> Iterator[Page]:  # noqa: ANN401
    """A fresh browser context on the portal; screenshots go to ``tmp_path`` (or ``$BRICKSMITH_SHOTS``)."""
    context = new_context(browser)
    shots = tmp_path
    if os.environ.get("BRICKSMITH_SHOTS"):
        shots = tmp_path.__class__(os.environ["BRICKSMITH_SHOTS"])
        shots.mkdir(parents=True, exist_ok=True)
    yield Page(context, portal, shots)
    context.close()
