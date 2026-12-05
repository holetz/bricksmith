"""The axe-like check over every built-in screen, in the light and the dark theme, and over the open palette."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.portal.registry import Registry
from tests.unit.portal.browser.a11y import AllPanels, violations
from tests.unit.portal.browser.conftest import Page

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

PANEL_IDS = [p.id for p in Registry.load(plugins=[]).panels]


@pytest.fixture
def everything(tmp_path: Path) -> Iterator[AllPanels]:
    """The portal with every built-in panel on a free port."""
    started = AllPanels(tmp_path).start()
    yield started  # type: ignore[misc]
    started.stop()


@pytest.fixture
def screen(browser: Any, everything: AllPanels, tmp_path: Path) -> Iterator[Page]:  # noqa: ANN401
    """A signed-in page on the all-panels portal."""
    context = browser.new_context(viewport={"width": 1280, "height": 860})
    page = Page(context, everything, tmp_path)
    page.sign_in()
    yield page
    context.close()


def _settle(page: Page) -> None:
    """Wait for the screen's own loading state to end (the screen shows data, an error or an empty state)."""
    page.page.wait_for_function(
        "() => !document.querySelector('[data-test=screen] [data-test=loading]:not([data-sample] *)')", timeout=30000
    )


@pytest.mark.parametrize("theme", ["light", "dark"])
@pytest.mark.parametrize("panel_id", PANEL_IDS)
def test_every_builtin_screen_passes_the_check(screen: Page, panel_id: str, theme: str) -> None:
    screen.page.evaluate(f"() => localStorage.setItem('portal-theme', '{theme}')")
    screen.page.goto(f"{screen.portal.url}/#/{panel_id}")
    screen.page.reload()
    screen.page.wait_for_selector(f"[data-test=screen][data-panel={panel_id}]")
    _settle(screen)
    assert screen.page.locator("html").get_attribute("data-theme") == theme
    assert violations(screen.page) == []


def test_the_open_palette_passes_the_check(screen: Page) -> None:
    screen.page.keyboard.press("Control+k")
    screen.page.wait_for_selector("[data-test=palette]")
    assert violations(screen.page) == []


def test_the_check_finds_what_it_claims_to(screen: Page) -> None:
    screen.page.set_content(
        "<html><body><button></button><img src=x><input id=a><input id=a>"
        "<p id=faint>faint</p><div aria-labelledby=ghost>x</div></body></html>"
    )
    # the portal's content security policy refuses an inline style attribute, so the colours go through the CSSOM
    screen.page.evaluate(
        "() => { const p = document.getElementById('faint'); p.style.color = '#bbb'; p.style.background = '#fff'; }"
    )
    found = " | ".join(violations(screen.page))
    for expected in (
        "html has no lang", "expected one main landmark", "expected one visible h1", "duplicate id a",
        "control without an accessible name: button", "img without alt", "low contrast", "missing id ghost",
    ):  # fmt: skip
        assert expected in found, expected
