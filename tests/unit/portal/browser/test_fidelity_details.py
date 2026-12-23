"""What the whole portal keeps while it is used: the focus when data arrives, and the colours a legend promises."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
from playwright.sync_api import expect

from tests.fixtures.portal_browser import Page, new_context
from tests.unit.portal.browser.fidelity import LOST, REMEMBER, ROUTES, Everything, address

if TYPE_CHECKING:
    from collections.abc import Iterator

    from playwright.sync_api import Route

CASES = [(panel, view) for panel, views in ROUTES.items() for view in views]
NAMES = [address(*case)[2:42] for case in CASES]
#: Two frames: what the page draws after the last answer is on screen.
DRAWN = "() => new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(() => done(true))))"


@pytest.fixture(scope="module")
def everything(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Everything]:
    """One portal for the module: the checks only read."""
    with pytest.MonkeyPatch.context() as patch:
        started = Everything(tmp_path_factory.mktemp("details"), patch)
        started.start()
        yield started
        started.stop()


@pytest.fixture(scope="module")
def walker(browser: Any, everything: Everything) -> Iterator[Page]:  # noqa: ANN401
    """One signed-in page, moved from route to route as a person does."""
    context = new_context(browser, viewport={"width": 1440, "height": 900})
    page = Page(context, everything, everything.shots)
    page.sign_in()
    yield page
    context.close()


def go(walker: Page, panel: str, view: str) -> None:
    """Follow the address until the screen shows its data."""
    walker.page.evaluate("(hash) => { location.hash = hash; }", address(panel, view))
    expect(walker.page.locator("[data-test=screen]")).to_have_attribute("data-panel", panel)
    settled(walker)


def settled(walker: Page) -> None:
    """Wait until nothing loads and the last answer is drawn."""
    walker.page.wait_for_load_state("networkidle")
    walker.ready()
    expect(walker.page.locator(".mon .skeleton")).to_have_count(0)
    walker.page.evaluate(DRAWN)


@pytest.mark.parametrize(("panel", "view"), CASES, ids=NAMES)
def test_arriving_data_takes_no_control_away(walker: Page, panel: str, view: str) -> None:
    page = walker.page
    go(walker, "about" if panel != "about" else "help", "")
    held: list[Route] = []
    page.route("**/api/**", held.append)
    try:
        page.evaluate("() => { window.kept = new Map(); }")
        page.evaluate("(hash) => { location.hash = hash; }", address(panel, view))
        expect(page.locator("[data-test=screen]")).to_have_attribute("data-panel", panel)
        expect(page.locator("main")).to_be_focused()
        quiet = 0
        while quiet < 5:  # one answer at a time, so a control drawn by the first read is there when the second lands
            page.evaluate(DRAWN)
            page.evaluate(REMEMBER)
            quiet = 0 if held else quiet + 1
            if held:
                route = held.pop(0)
                with page.expect_event("requestfinished", lambda r, mine=route.request: r == mine):
                    route.continue_()
        assert page.evaluate(LOST) == []
        # the capture view is a dialog, and a dialog takes the focus when it opens
        expect(page.locator("[role=dialog] input" if view == "new" else "main").first).to_be_focused()
    finally:
        page.unroute("**/api/**")
        settled(walker)


@pytest.mark.parametrize(("panel", "view"), CASES, ids=NAMES)
def test_a_refresh_keeps_every_control_and_the_focus(walker: Page, panel: str, view: str) -> None:
    page = walker.page
    go(walker, panel, view)
    page.evaluate("() => { window.kept = new Map(); }")
    assert page.evaluate(REMEMBER) > 10
    page.evaluate(
        "() => { const all = [...window.kept.keys()].filter((e) => e.closest('.screen'));"
        " window.last = all[all.length - 1] || document.querySelector('main'); window.last.focus(); }"
    )
    focused = "() => document.activeElement === window.last"
    assert page.evaluate(focused)
    with page.expect_response("**/api/panels"):
        page.evaluate("() => document.querySelector('[data-test=refresh]').click()")
    settled(walker)
    assert page.evaluate(LOST) == []
    assert page.evaluate(focused)
    assert walker.console == []
