"""The assistant drawer in Chromium over a fake provider: every screen, streaming, usage, context, settings, clear."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

import pytest
from playwright.sync_api import expect

from tests.unit.portal.browser.a11y import violations
from tests.unit.portal.browser.assistant_harness import AssistantHarness, Fake

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from playwright.sync_api import Route

    from tests.fixtures.portal_browser import Page


PORTAL_FIXTURE = "assistant_portal"  # the portal the shared ``page`` fixture signs in to


@pytest.fixture
def assistant_portal(tmp_path: Path) -> Iterator[AssistantHarness]:
    """The portal over the fake provider, on its own port (shadows the shell's fixture)."""
    started = AssistantHarness(tmp_path).start()
    yield started
    started.stop()


def fake(page: Page) -> Fake:
    portal: AssistantHarness = page.portal  # type: ignore[assignment]
    return portal.fake


def ask(page: Page, text: str) -> None:
    page.page.fill("[data-test=assistant-input]", text)
    page.page.click("[data-test=assistant-send]")


def test_the_drawer_opens_on_every_screen_and_shows_the_provider_before_anything_is_sent(page: Page) -> None:
    page.sign_in()
    for route in ("#/about", "#/jobs"):
        page.page.goto(f"{page.portal.url}/{route}")
        page.ready()
        page.page.click("[data-test=assistant-open]")
        expect(page.page.locator("[data-test=assistant-provider]")).to_contain_text("gateway · endpoint-a")
        expect(page.page.locator("[data-test=assistant-usage]")).to_have_text("No tokens used yet.")
        page.page.click("[data-test=assistant-close]")
        expect(page.page.locator("[data-test=assistant]")).to_have_count(0)
    assert fake(page).calls == [], "opening the drawer contacts no provider"
    assert page.console == []


def test_an_answer_streams_with_usage_and_the_screen_context_goes_with_the_message(page: Page) -> None:
    page.sign_in("#/jobs")
    page.page.click("[data-test=assistant-open]")
    ask(page, "hello")
    answer = page.page.locator("[data-test=assistant-messages] .assistant-assistant .assistant-text")
    expect(answer).to_have_text("You asked: [endpoint-a]")
    usage = page.page.locator("[data-test=assistant-usage]")
    expect(usage).to_contain_text("52 tokens")
    expect(usage).to_contain_text("last answer 40 in, 12 out")
    sent = fake(page).calls[0]["messages"][-1].content
    assert "Screen context" in sent
    expect(page.page.locator("[data-test=assistant] .assistant-screen")).to_contain_text("On this screen · Jobs")
    assert '"panel": "jobs"' in sent
    assert "one job failed" in sent
    assert page.page.locator("[style]").count() == 0
    assert violations(page.page) == []
    page.shot("assistant-answer")
    assert page.console == []


def test_the_context_can_be_left_out_and_the_provider_and_model_are_chosen_in_settings(page: Page) -> None:
    page.sign_in("#/jobs")
    page.page.click("[data-test=assistant-open]")
    page.page.click("[data-test=assistant-settings] summary")
    page.page.uncheck("[data-test=assistant-context]")
    page.page.select_option("[data-test=assistant-provider-select]", "local")
    page.page.fill("[data-test=assistant-model]", "big-1")
    expect(page.page.locator("[data-test=assistant-provider]")).to_contain_text("local · big-1")
    ask(page, "hello")
    expect(page.page.locator(".assistant-assistant")).to_contain_text("[big-1]")
    sent = fake(page).calls[0]["messages"][-1].content
    assert "Screen context" not in sent
    page.page.reload()
    page.ready()
    page.page.click("[data-test=assistant-open]")
    expect(page.page.locator("[data-test=assistant-provider]")).to_contain_text("local · big-1")


def test_a_read_only_tool_round_shows_only_the_final_answer(page: Page) -> None:
    page.sign_in("#/jobs")
    page.page.click("[data-test=assistant-open]")
    ask(page, "what failed?")
    expect(page.page.locator(".assistant-assistant")).to_contain_text("The nightly job failed.")
    expect(page.page.locator("[data-test=assistant-messages]")).not_to_contain_text("<tool>")


def test_the_conversation_survives_navigation_reloads_from_history_and_clears(page: Page) -> None:
    page.sign_in("#/jobs")
    page.page.click("[data-test=assistant-open]")
    ask(page, "first question")
    expect(page.page.locator(".assistant-assistant")).to_contain_text("You asked")
    page.page.click("[data-panel=about]")
    page.page.wait_for_selector("[data-test=about]")
    expect(page.page.locator(".assistant-user .assistant-text")).to_have_text("first question")
    page.page.click("[data-test=assistant-new]")
    expect(page.page.locator("[data-test=assistant-messages] li.muted")).to_have_count(1)
    history = page.page.locator("[data-test=assistant-history] option")
    expect(history).to_have_text(["New conversation", "first question"])
    page.page.select_option("[data-test=assistant-history]", index=1)
    expect(page.page.locator(".assistant-user")).to_contain_text("first question")
    page.page.click("[data-test=assistant-clear]")
    expect(history).to_have_count(1)
    expect(page.page.locator(".assistant-msg")).to_have_count(0)


def test_escape_closes_the_drawer(page: Page) -> None:
    page.sign_in()
    page.page.click("[data-test=assistant-open]")
    expect(page.page.locator("[data-test=assistant-input]")).to_be_focused()
    page.page.keyboard.press("Escape")
    expect(page.page.locator("[data-test=assistant]")).to_have_count(0)


def test_an_over_budget_or_failing_provider_is_said_in_words(page: Page) -> None:
    page.sign_in("#/jobs")
    refusal = '{"error": "this conversation used its budget"}'
    page.page.route(
        "**/api/assistant/chat", lambda route: route.fulfill(status=429, content_type="application/json", body=refusal)
    )
    page.page.click("[data-test=assistant-open]")
    ask(page, "hello")
    expect(page.page.locator("[data-test=error]")).to_contain_text("used its budget")
    expect(page.page.locator("[data-test=assistant-messages]")).to_have_count(1)


def test_a_message_that_got_no_answer_is_sent_once(page: Page) -> None:
    page.sign_in("#/jobs")
    page.page.click("[data-test=assistant-open]")
    sent: list[str] = []

    def cut(route: Route) -> None:
        sent.append(route.request.method)
        route.abort("connectionreset")

    page.page.route("**/api/assistant/chat", cut)
    ask(page, "hello")
    page.page.wait_for_timeout(600)  # longer than the pause before a repeat of a read
    assert sent == ["POST"]


#: Longer than the drawer sends of a screen, and shorter than the server's own limit.
LONG = """() => {
  const text = document.createElement("p");
  text.textContent = "tray ".repeat(1000);
  document.querySelector("article.screen").append(text);
}"""


def test_a_cut_of_the_screen_is_marked_for_the_model_and_said_in_the_drawer(page: Page) -> None:
    page.sign_in("#/jobs")
    page.page.click("[data-test=assistant-open]")
    ask(page, "hello")
    expect(page.page.locator(".assistant-assistant")).to_contain_text("You asked")
    expect(page.page.locator("[data-test=assistant-cut]")).to_have_count(0)
    page.page.evaluate(LONG)
    ask(page, "and now?")
    expect(page.page.locator("[data-test=assistant-cut]")).to_contain_text("Only part of this screen was sent")
    expect(page.page.locator("[data-test=assistant-usage]")).to_contain_text("104 tokens")
    whole, part = (call["messages"][-1].content for call in fake(page).calls)
    assert "more characters not shown" not in whole
    assert re.search(r"… \[\d+ more characters not shown\]", part)
    assert violations(page.page) == []
    page.shot("assistant-cut")
    page.page.click("[data-test=assistant-new]")
    expect(page.page.locator("[data-test=assistant-cut]")).to_have_count(0)
    assert page.console == []


def test_a_cut_made_by_the_server_is_said_too(page: Page) -> None:
    page.sign_in("#/jobs")
    page.page.click("[data-test=assistant-open]")
    # Each quote is two characters in JSON, so a text the browser sends whole may still be cut by the server.
    page.page.evaluate("() => { document.querySelector('article.screen').textContent = '\"'.repeat(3990); }")
    ask(page, "hello")
    expect(page.page.locator("[data-test=assistant-cut]")).to_be_visible()
    expect(page.page.locator(".assistant-assistant")).to_contain_text("You asked")
    assert "more characters not shown" in fake(page).calls[0]["messages"][-1].content


def test_the_project_file_and_its_diff_never_go_with_a_message(page: Page, tmp_path: Path) -> None:
    pasted = "hunter2-invented"
    text = f'# mine\n[portal]\nwarehouse = "{pasted}"\nrefresh_seconds = 600\n'
    (tmp_path / "demo-project" / "bricksmith.toml").write_text(text, encoding="utf-8")
    page.sign_in("#/settings")
    page.page.fill("[name=refresh_seconds]", "45")
    page.page.click("[data-test=preview]")
    expect(page.page.locator("[data-test=diff]")).to_contain_text(pasted)
    page.page.click("[data-pick=file]")
    expect(page.page.locator("[data-test=file]")).to_contain_text(pasted)
    page.page.click("[data-test=assistant-open]")
    ask(page, "hello")
    expect(page.page.locator(".assistant-assistant")).to_contain_text("You asked")
    [sent] = [m.content for m in fake(page).calls[0]["messages"] if "Screen context" in m.content]
    assert "are never sent" in sent
    assert "Preview" in sent
    assert pasted not in str(fake(page).calls)
    assert "# mine" not in sent
    expect(page.page.locator("[data-test=file]")).to_be_visible()  # the screen itself did not change
    expect(page.page.locator("[data-test=diff]")).to_be_visible()
    assert page.page.locator("[data-private][style]").count() == 0
