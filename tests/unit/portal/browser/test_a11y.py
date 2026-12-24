"""The axe-like check over every built-in screen, in the light and the dark theme, and over the open palette."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
from playwright.sync_api import expect

from bricksmith.portal.registry import Registry
from tests.fixtures.portal_browser import Page, new_context
from tests.unit.portal.browser.a11y import AllPanels, violations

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
    context = new_context(browser)
    page = Page(context, everything, tmp_path)
    page.sign_in()
    yield page
    context.close()


@pytest.mark.parametrize("theme", ["light", "dark"])
@pytest.mark.parametrize("panel_id", PANEL_IDS)
def test_every_builtin_screen_passes_the_check(screen: Page, panel_id: str, theme: str) -> None:
    screen.page.evaluate(f"() => localStorage.setItem('portal-theme', '{theme}')")
    screen.page.goto(f"{screen.portal.url}/#/{panel_id}")
    screen.page.reload()
    screen.page.wait_for_selector(f"[data-test=screen][data-panel={panel_id}]")
    screen.ready()
    expect(screen.page.locator("html")).to_have_attribute("data-theme", theme)
    assert violations(screen.page) == []


def test_the_open_palette_passes_the_check(screen: Page) -> None:
    screen.page.keyboard.press("Control+k")
    screen.page.wait_for_selector("[data-test=palette]")
    assert violations(screen.page) == []


#: What the shell's skip link is called in a finding.
LINK = 'a.skip-link: "Skip to content"'


def sheet(screen: Page, css: str) -> None:
    """Put ``css`` over the page's own sheets, through the CSSOM the portal's content security policy allows."""
    screen.page.evaluate(
        "(css) => { const s = new CSSStyleSheet(); s.replaceSync(css); document.adoptedStyleSheets = css ? [s] : []; }",
        css,
    )


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_the_skip_link_is_measured_while_it_has_the_focus(screen: Page, theme: str) -> None:
    screen.page.evaluate("(t) => localStorage.setItem('portal-theme', t)", theme)
    screen.page.reload()
    screen.ready()
    expect(screen.page.locator("html")).to_have_attribute("data-theme", theme)
    link = f":root[data-theme={theme}] .skip-link"
    assert violations(screen.page) == []
    sheet(screen, f"{link}:focus {{ color: #777; background: #888; }}")
    assert violations(screen.page) == [f"low contrast 1.26 on the focused {LINK}"]
    sheet(screen, f"{link}:focus {{ color: #777; background: #fff; }}")  # 4.48, just under the limit
    assert violations(screen.page) == [f"low contrast 4.48 on the focused {LINK}"]
    sheet(screen, f"{link}:not(:focus) {{ color: #777; background: #888; }}")  # nobody sees it there
    assert violations(screen.page) == []
    sheet(screen, f"{link}:focus {{ top: -4rem; }}")
    assert violations(screen.page) == ["a.skip-link is out of sight with the focus on it"]
    sheet(screen, ".skip-link { display: none; }")
    assert violations(screen.page) == ["the keyboard does not reach a.skip-link"]
    sheet(screen, "")
    assert violations(screen.page) == []


def test_the_check_gives_the_focus_back(screen: Page) -> None:
    screen.page.focus("[data-test=theme]")
    assert violations(screen.page) == []
    expect(screen.page.locator("[data-test=theme]")).to_be_focused()


#: A slow page with an effect that waits for the paint, as the shell's focus on a new screen does: it runs in a timer
#: after the next frame. A key pressed before that frame meets it, so a check that does not wait fails every time.
LATE_FOCUS = """() => {
  window.requestAnimationFrame = (run) => setTimeout(run, 500);
  let ran = false;
  const effect = () => { if (!ran) { ran = true; document.getElementById("main-content").focus(); } };
  requestAnimationFrame(() => setTimeout(effect));
  document.addEventListener("keydown", effect, true);
}"""


def test_the_check_lets_the_focus_of_a_new_screen_land_first(screen: Page) -> None:
    screen.page.evaluate(LATE_FOCUS)
    assert violations(screen.page) == []
    expect(screen.page.locator("#main-content")).to_be_focused()  # given back to where the new screen put it


@pytest.mark.parametrize("event", ["focusin", "keydown"])
def test_a_page_that_steals_the_focus_still_fails(screen: Page, event: str) -> None:
    screen.page.evaluate(
        "(event) => document.addEventListener(event, (e) => { if (e.target.id !== 'main-content')"
        " document.getElementById('main-content').focus(); }, true)",
        event,
    )
    assert violations(screen.page) == ["the keyboard does not reach a.skip-link"]


def test_the_contrast_check_leaves_out_only_what_it_says(screen: Page) -> None:
    screen.page.set_content(
        "<html lang=en><body><main><h1>Title</h1><button disabled>off</button><p aria-disabled=true>off too</p>"
        "<p class=sr-only id=clipped>clipped</p><p class=sr-only id=drawn>drawn</p><p hidden>hidden</p>"
        "<p id=plain>plain</p><p aria-hidden=true id=mark>mark</p></main></body></html>"
    )
    sheet(
        screen,
        "body * { color: #bbb; background: #fff; } h1 { color: #000; }"
        " #clipped { position: absolute; width: 1px; height: 1px; overflow: hidden; }",
    )
    assert violations(screen.page) == [
        'low contrast 1.92 on p#drawn.sr-only: "drawn"', 'low contrast 1.92 on p#plain: "plain"',
        'low contrast 1.92 on p#mark: "mark"',
    ]  # fmt: skip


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
