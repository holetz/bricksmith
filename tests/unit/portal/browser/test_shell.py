"""The portal shell in Chromium, offline over fake panels: sign-in, navigation, palette, routes, theme and states."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

import pytest
from playwright.sync_api import expect

if TYPE_CHECKING:
    from playwright.sync_api import Route

    from tests.fixtures.portal_browser import Page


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
    expect(page.page.locator(".nav-group h2")).to_have_text(["tasks", "data", "support"], ignore_case=True)
    page.expect_nav_states({"about": "ok", "queue": "attention", "warehouse": "unknown"})
    expect(page.page.locator("[data-panel=queue] .count")).to_have_text("2")
    expect(page.page.locator("[data-test=screen]")).to_have_attribute("data-panel", "queue")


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
    page.page.keyboard.press("ArrowUp")
    page.page.keyboard.press("Enter")
    page.page.wait_for_selector("[data-test=queue]")
    page.page.keyboard.press("Control+k")
    palette.wait_for()
    page.page.keyboard.press("Escape")
    expect(palette).to_have_count(0)


def test_the_top_bar_shows_freshness_refreshes_and_toggles_the_theme(page: Page) -> None:
    page.sign_in()
    freshness = page.page.locator("[data-test=freshness]")
    expect(freshness).to_have_text(re.compile(r"^Connected · read "))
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


def _drop_first(page: Page, pattern: str) -> list[str]:
    """Cut the connection of the first request matching ``pattern``; return the list every match is added to."""
    seen: list[str] = []

    def answer(route: Route) -> None:
        seen.append(route.request.method)
        if len(seen) == 1:
            route.abort("connectionreset")
        else:
            route.continue_()

    page.page.route(pattern, answer)
    return seen


def test_a_read_that_got_no_answer_is_asked_once_more(page: Page) -> None:
    seen = _drop_first(page, "**/api/panels")
    page.sign_in("#/queue")
    page.page.wait_for_selector("[data-test=queue]")
    assert len(seen) >= 2


def test_a_write_that_got_no_answer_is_sent_once(page: Page) -> None:
    page.sign_in("#/queue")
    seen = _drop_first(page, "**/api/panels/queue/act")
    offline = page.page.evaluate(
        """async () => {
          const { api } = await import("/static/js/kit.js");
          try { await api("/api/panels/queue/act", { method: "POST", body: {} }); return false; }
          catch (error) { return error.offline; }
        }"""
    )
    assert offline is True
    assert seen == ["POST"]


def test_a_screen_that_never_shows_says_what_the_page_did(page: Page) -> None:
    page.page.set_default_timeout(3000)
    page.page.route("**/api/panels", lambda route: route.abort("connectionreset"))
    with pytest.raises(AssertionError) as failure:
        page.sign_in("#/queue")
    said = str(failure.value)
    assert "/api/panels" in said
    assert "ERR_CONNECTION_RESET" in said
    assert "The portal server cannot be reached" in said


def test_an_answer_with_an_http_error_is_not_asked_again(page: Page) -> None:
    page.sign_in("#/queue")
    seen: list[str] = []

    def answer(route: Route) -> None:
        seen.append(route.request.url)
        route.fulfill(status=503, json={"error": "source down"})

    page.page.route("**/api/panels/queue/once", answer)
    status = page.page.evaluate(
        """async () => {
          const { api } = await import("/static/js/kit.js");
          try { await api("/api/panels/queue/once"); return 200; } catch (error) { return error.status; }
        }"""
    )
    assert status == 503
    page.page.wait_for_timeout(600)  # longer than the pause before a repeat
    assert len(seen) == 1
