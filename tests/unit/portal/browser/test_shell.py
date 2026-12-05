"""The portal shell in Chromium, offline over fake panels: sign-in, navigation, palette, routes, theme and states."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from tests.unit.portal.browser.conftest import Page


def test_the_link_signs_in_once_and_the_shell_loads_without_a_console_error(page: Page) -> None:
    link = page.portal.link()
    page.page.goto(link)
    page.page.wait_for_url(f"{page.portal.url}/")
    page.page.wait_for_selector("[data-test=screen]")
    assert page.page.title() == "demo-project · Project portal"
    page.shot("portal-overview")
    assert page.console == []
    other = page.context.browser.new_context()
    try:
        spent = other.new_page()
        answer = spent.goto(link)
        assert answer is not None
        assert answer.status == 401
        assert "already used or has expired" in spent.content()
        assert spent.goto(f"{page.portal.url}/api/summary").status == 401  # type: ignore[union-attr]
    finally:
        other.close()


def test_navigation_groups_panels_by_section_and_every_state_carries_its_word(page: Page) -> None:
    page.sign_in()
    sections = page.page.locator(".nav-group h2").all_inner_texts()
    assert [s.lower() for s in sections] == ["overview", "work", "data"]
    states = {
        a.get_attribute("data-panel"): a.locator("[data-state]").inner_text().split()[-1]
        for a in page.page.locator(".nav-group a").all()
    }
    assert states == {"about": "ok", "queue": "attention", "warehouse": "unknown"}
    assert page.page.locator("[data-panel=queue] .count").inner_text() == "2"
    assert page.page.locator("[data-test=screen]").get_attribute("data-panel") == "about"


def test_the_about_screen_shows_its_data_source_and_cli(page: Page) -> None:
    page.sign_in("#/about")
    page.page.wait_for_selector("[data-test=project]")
    assert page.page.locator("[data-test=project]").inner_text() == "demo-project"
    assert page.page.locator("[data-test=source]").inner_text() == "bricksmith.toml"
    assert page.page.locator("[data-test=cli]").inner_text().startswith("bricksmith portal panels --project ")
    assert page.console == []


def test_hash_routes_open_a_panel_and_its_view(page: Page) -> None:
    page.sign_in("#/queue/pending")
    page.page.wait_for_selector("[data-test=queue] li")
    assert page.page.locator("[data-test=view]").inner_text() == "view: pending"
    assert page.page.locator("[data-test=queue] li").all_inner_texts() == ["Review A", "Review B"]
    assert page.page.locator("[data-test=cli]").inner_text().startswith("bricksmith queue list --project ")
    assert page.page.locator("a[aria-current=page]").get_attribute("data-panel") == "queue"
    page.page.click("[data-panel=about]")
    page.page.wait_for_selector("[data-test=about]")
    assert page.page.url.endswith("#/about")
    page.page.goto(f"{page.portal.url}/#/nothing")
    page.page.wait_for_selector("[data-test=error]")
    assert 'No panel named "nothing".' in page.page.locator("[data-test=error]").inner_text()


def test_an_unavailable_panel_says_why_with_the_word_unknown(page: Page) -> None:
    page.sign_in("#/warehouse")
    unavailable = page.page.locator("[data-test=unavailable]")
    unavailable.wait_for()
    assert "unknown" in unavailable.inner_text()
    assert "no warehouse configured ([portal] warehouse)" in unavailable.inner_text()
    assert page.page.locator("[data-test=source]").inner_text() == "system tables"


def test_ctrl_k_opens_the_palette_that_filters_and_navigates_by_keyboard(page: Page) -> None:
    page.sign_in()
    page.page.keyboard.press("Control+k")
    palette = page.page.locator("[data-test=palette]")
    palette.wait_for()
    page.page.keyboard.type("ware")
    palette.locator("li").nth(1).wait_for(state="detached")
    assert palette.locator("li").inner_text().startswith("Warehouse usage")
    page.page.keyboard.press("Enter")
    page.page.wait_for_selector("[data-test=unavailable]")
    assert page.page.url.endswith("#/warehouse")
    assert palette.count() == 0
    page.page.click("[data-test=open-palette]")
    palette.wait_for()
    page.page.keyboard.press("ArrowDown")
    page.page.keyboard.press("Enter")
    page.page.wait_for_selector("[data-test=queue]")
    page.page.keyboard.press("Control+k")
    page.page.keyboard.press("Escape")
    assert palette.count() == 0


def test_the_top_bar_shows_freshness_refreshes_and_toggles_the_theme(page: Page) -> None:
    page.sign_in()
    freshness = page.page.locator("[data-test=freshness]")
    page.page.locator("[data-test=freshness]", has_text="Updated").wait_for()
    assert re.search(r"Updated .+ · refreshes every 30 s", freshness.inner_text())
    with page.page.expect_response(lambda r: r.url.endswith("/api/panels")):
        page.page.click("[data-test=refresh]")
    before = page.page.evaluate("document.documentElement.getAttribute('data-theme')")
    page.page.click("[data-test=theme]")
    page.page.locator(f"html:not([data-theme={before}])").wait_for(state="attached")
    after = page.page.evaluate("document.documentElement.getAttribute('data-theme')")
    assert {before, after} == {"light", "dark"}
    page.shot(f"portal-{after}")
    page.page.reload()
    page.page.wait_for_selector("[data-test=screen]")
    page.page.locator(f"html[data-theme={after}]").wait_for(state="attached")


def test_a_lost_server_shows_the_offline_state(page: Page) -> None:
    page.sign_in()
    page.page.route("**/api/**", lambda route: route.abort())
    page.page.click("[data-test=refresh]")
    page.page.wait_for_selector("[data-test=offline]")
    page.page.locator("[data-test=freshness]", has_text="Offline").wait_for()
    assert page.page.locator("[data-test=screen]").count() == 1  # the last data stays on screen
