"""The portal shell in Chromium, offline over fake panels: sign-in, navigation, palette, routes, theme and states."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from playwright.sync_api import expect

if TYPE_CHECKING:
    from tests.unit.portal.browser.conftest import Page


def test_the_link_signs_in_once_and_the_shell_loads_without_a_console_error(page: Page) -> None:
    link = page.portal.link()
    page.page.goto(link)
    page.page.wait_for_url(f"{page.portal.url}/")
    page.ready()
    expect(page.page).to_have_title("demo-project · Project portal")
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
    expect(page.page.locator(".nav-group h2")).to_have_text(["overview", "work", "data"], ignore_case=True)
    expect(page.page.locator(".nav-group a")).to_have_count(3)
    states = {
        a.get_attribute("data-panel"): a.locator("[data-state]").inner_text().split()[-1]
        for a in page.page.locator(".nav-group a").all()
    }
    assert states == {"about": "ok", "queue": "attention", "warehouse": "unknown"}
    expect(page.page.locator("[data-panel=queue] .count")).to_have_text("2")
    expect(page.page.locator("[data-test=screen]")).to_have_attribute("data-panel", "about")


def test_the_about_screen_shows_its_data_source_and_cli(page: Page) -> None:
    page.sign_in("#/about")
    expect(page.page.locator("[data-test=project]")).to_have_text("demo-project")
    expect(page.page.locator("[data-test=source]")).to_have_text("bricksmith.toml")
    expect(page.page.locator("[data-test=cli]")).to_have_text(re.compile(r"^bricksmith portal panels --project "))
    assert page.console == []


def test_hash_routes_open_a_panel_and_its_view(page: Page) -> None:
    page.sign_in("#/queue/pending")
    expect(page.page.locator("[data-test=view]")).to_have_text("view: pending")
    expect(page.page.locator("[data-test=queue] li")).to_have_text(["Review A", "Review B"])
    expect(page.page.locator("[data-test=cli]")).to_have_text(re.compile(r"^bricksmith queue list --project "))
    expect(page.page.locator("a[aria-current=page]")).to_have_attribute("data-panel", "queue")
    page.page.click("[data-panel=about]")
    page.page.wait_for_selector("[data-test=about]")
    expect(page.page).to_have_url(re.compile(r"#/about$"))
    page.page.goto(f"{page.portal.url}/#/nothing")
    expect(page.page.locator("[data-test=error]")).to_contain_text('No panel named "nothing".')


def test_an_unavailable_panel_says_why_with_the_word_unknown(page: Page) -> None:
    page.sign_in("#/warehouse")
    unavailable = page.page.locator("[data-test=unavailable]")
    expect(unavailable).to_contain_text("unknown")
    expect(unavailable).to_contain_text("no warehouse configured ([portal] warehouse)")
    expect(page.page.locator("[data-test=source]")).to_have_text("system tables")


def test_ctrl_k_opens_the_palette_that_filters_and_navigates_by_keyboard(page: Page) -> None:
    page.sign_in()
    page.page.keyboard.press("Control+k")
    palette = page.page.locator("[data-test=palette]")
    palette.wait_for()
    page.page.keyboard.type("ware")
    expect(palette.locator("li")).to_have_count(1)
    expect(palette.locator("li")).to_have_text(re.compile(r"^Warehouse usage"))
    page.page.keyboard.press("Enter")
    page.page.wait_for_selector("[data-test=unavailable]")
    expect(page.page).to_have_url(re.compile(r"#/warehouse$"))
    expect(palette).to_have_count(0)
    page.page.click("[data-test=open-palette]")
    palette.wait_for()
    page.page.keyboard.press("ArrowDown")
    page.page.keyboard.press("Enter")
    page.page.wait_for_selector("[data-test=queue]")
    page.page.keyboard.press("Control+k")
    palette.wait_for()
    page.page.keyboard.press("Escape")
    expect(palette).to_have_count(0)


def test_the_top_bar_shows_freshness_refreshes_and_toggles_the_theme(page: Page) -> None:
    page.sign_in()
    freshness = page.page.locator("[data-test=freshness]")
    expect(freshness).to_have_text(re.compile(r"Updated .+ · refreshes every 30 s"))
    with page.page.expect_response(lambda r: r.url.endswith("/api/panels")):
        page.page.click("[data-test=refresh]")
    before = page.page.evaluate("document.documentElement.getAttribute('data-theme')")
    page.page.click("[data-test=theme]")
    page.page.locator(f"html:not([data-theme={before}])").wait_for(state="attached")
    after = page.page.evaluate("document.documentElement.getAttribute('data-theme')")
    assert {before, after} == {"light", "dark"}
    page.shot(f"portal-{after}")
    page.page.reload()
    page.ready()
    expect(page.page.locator("html")).to_have_attribute("data-theme", after)


def test_a_lost_server_shows_the_offline_state(page: Page) -> None:
    page.sign_in()
    page.page.route("**/api/**", lambda route: route.abort())
    page.page.click("[data-test=refresh]")
    page.page.wait_for_selector("[data-test=offline]")
    expect(page.page.locator("[data-test=freshness]")).to_contain_text("Offline")
    expect(page.page.locator("[data-test=screen]")).to_have_count(1)  # the last data stays on screen
