"""The assistant drawer in Chromium over a fake provider: every screen, streaming, usage, context, settings, clear."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from tests.unit.portal.browser.assistant_harness import AssistantHarness, Fake

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from tests.unit.portal.browser.conftest import Page


@pytest.fixture
def portal(tmp_path: Path) -> Iterator[AssistantHarness]:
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
        page.page.wait_for_selector("[data-test=screen]")
        page.page.click("[data-test=assistant-open]")
        page.page.wait_for_selector("[data-test=assistant]")
        page.page.locator("[data-test=assistant-provider]", has_text="gateway · endpoint-a").wait_for()
        assert page.page.locator("[data-test=assistant-usage]").inner_text() == "No tokens used yet."
        page.page.click("[data-test=assistant-close]")
        assert page.page.locator("[data-test=assistant]").count() == 0
    assert fake(page).calls == [], "opening the drawer contacts no provider"
    assert page.console == []


def test_an_answer_streams_with_usage_and_the_screen_context_goes_with_the_message(page: Page) -> None:
    page.sign_in("#/jobs")
    page.page.click("[data-test=assistant-open]")
    ask(page, "hello")
    page.page.locator("[data-test=assistant-messages] .assistant-assistant", has_text="[endpoint-a]").wait_for()
    assert page.page.locator("[data-test=assistant-messages] .assistant-assistant .assistant-text").inner_text() == (
        "You asked: [endpoint-a]"
    )
    page.page.locator("[data-test=assistant-usage]", has_text="52 tokens").wait_for()
    assert "last answer 40 in, 12 out" in page.page.locator("[data-test=assistant-usage]").inner_text()
    sent = fake(page).calls[0]["messages"][-1].content
    assert "Screen context" in sent
    assert '"panel": "jobs"' in sent
    assert "one job failed" in sent
    page.shot("assistant-answer")
    assert page.console == []


def test_the_context_can_be_left_out_and_the_provider_and_model_are_chosen_in_settings(page: Page) -> None:
    page.sign_in("#/jobs")
    page.page.click("[data-test=assistant-open]")
    page.page.click("[data-test=assistant-settings] summary")
    page.page.uncheck("[data-test=assistant-context]")
    page.page.select_option("[data-test=assistant-provider-select]", "local")
    page.page.fill("[data-test=assistant-model]", "big-1")
    page.page.locator("[data-test=assistant-provider]", has_text="local · big-1").wait_for()
    ask(page, "hello")
    page.page.locator(".assistant-assistant", has_text="[big-1]").wait_for()
    sent = fake(page).calls[0]["messages"][-1].content
    assert "Screen context" not in sent
    page.page.reload()
    page.page.wait_for_selector("[data-test=screen]")
    page.page.click("[data-test=assistant-open]")
    page.page.locator("[data-test=assistant-provider]", has_text="local · big-1").wait_for()


def test_a_read_only_tool_round_shows_only_the_final_answer(page: Page) -> None:
    page.sign_in("#/jobs")
    page.page.click("[data-test=assistant-open]")
    ask(page, "what failed?")
    page.page.locator(".assistant-assistant", has_text="The nightly job failed.").wait_for()
    assert "<tool>" not in page.page.locator("[data-test=assistant-messages]").inner_text()


def test_the_conversation_survives_navigation_reloads_from_history_and_clears(page: Page) -> None:
    page.sign_in("#/jobs")
    page.page.click("[data-test=assistant-open]")
    ask(page, "first question")
    page.page.locator(".assistant-assistant", has_text="You asked").wait_for()
    page.page.click("[data-panel=about]")
    page.page.wait_for_selector("[data-test=about]")
    assert page.page.locator(".assistant-user .assistant-text").inner_text() == "first question"
    page.page.click("[data-test=assistant-new]")
    assert page.page.locator("[data-test=assistant-messages] li.muted").count() == 1
    options = page.page.locator("[data-test=assistant-history] option").all_inner_texts()
    assert options == ["New conversation", "first question"]
    page.page.select_option("[data-test=assistant-history]", index=1)
    page.page.locator(".assistant-user", has_text="first question").wait_for()
    page.page.click("[data-test=assistant-clear]")
    page.page.locator("[data-test=assistant-history] option").nth(1).wait_for(state="detached")
    assert page.page.locator(".assistant-msg").count() == 0


def test_escape_closes_the_drawer(page: Page) -> None:
    page.sign_in()
    page.page.click("[data-test=assistant-open]")
    page.page.wait_for_selector("[data-test=assistant-input]")
    page.page.keyboard.press("Escape")
    assert page.page.locator("[data-test=assistant]").count() == 0


def test_an_over_budget_or_failing_provider_is_said_in_words(page: Page) -> None:
    page.sign_in("#/jobs")
    refusal = '{"error": "this conversation used its budget"}'
    page.page.route(
        "**/api/assistant/chat", lambda route: route.fulfill(status=429, content_type="application/json", body=refusal)
    )
    page.page.click("[data-test=assistant-open]")
    ask(page, "hello")
    page.page.locator("[data-test=error]", has_text="used its budget").wait_for()
    chunks: Any = page.page.locator("[data-test=assistant-messages]")
    assert chunks.count() == 1
