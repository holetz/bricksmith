"""What a person sees when a write of the Tasks screens is refused, lost, sent twice or not theirs to make."""
# ruff: noqa: EM101 - fixed codes

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING, Any

import pytest
from playwright.sync_api import expect

from bricksmith.portal.work.approval import AGENT, text_version
from bricksmith.portal.work.source import WorkRefusedError, WorkUnknownError
from tests.unit.portal.browser.a11y import violations
from tests.unit.portal.browser.test_tasks import Changing, TasksHarness

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from bricksmith.portal.work.models import SpecDetail, WriteResult
    from tests.fixtures.portal_browser import Page

PORTAL_FIXTURE = "writes_portal"
pytestmark = pytest.mark.usefixtures(PORTAL_FIXTURE)
CHANGED = "#12 changed after you read it (Design). Nothing was approved: read it as it is now and approve again."


class Edited(Changing):
    """The specs, with a Design that somebody else may write while the page is open."""

    design = ""

    def spec(self, spec_id: str) -> SpecDetail:
        found = super().spec(spec_id)
        return replace(found, bodies={**found.bodies, "Design": self.design}) if self.design else found

    def approve(self, spec_id: str, version: object = None) -> WriteResult:
        if version != text_version(self.spec(spec_id)):
            raise WorkRefusedError("work-text-changed", CHANGED, 409)
        return super().approve(spec_id, version)


@pytest.fixture
def writes_portal(tmp_path: Path) -> Iterator[TasksHarness]:
    started = TasksHarness(tmp_path, work=Edited()).start()
    yield started  # type: ignore[misc]
    started.stop()


def _work(page: Page) -> Any:  # noqa: ANN401 - the fake behind the portal
    portal: Any = page.portal
    return portal.work


def _open(page: Page, view: str, ready: str) -> None:
    page.sign_in(f"#/tasks/{view}")
    page.page.wait_for_selector(ready)


def test_an_approval_of_a_changed_text_is_refused_and_the_page_shows_the_new_one(page: Page) -> None:
    _open(page, "spec%3A12", "[data-test=approve]")
    _work(page).design = "Another shape, written meanwhile."
    page.page.click("[data-test=approve]")
    page.page.click("[data-test=confirm-yes]")
    expect(page.page.locator("[data-test=conflict]")).to_contain_text(CHANGED)
    expect(page.page.locator("[data-heading=Design]")).to_contain_text("Another shape, written meanwhile.")
    assert _work(page).calls == []
    page.shot("tasks-approve-changed")
    page.page.click("[data-test=approve]")
    page.page.click("[data-test=confirm-yes]")
    page.page.wait_for_selector("[data-test=notice]:has-text('#12 approved')")
    assert _work(page).calls == [("approve", "12")]


def test_a_spec_read_in_part_is_not_offered_for_approval(page: Page) -> None:
    _work(page).lost = ("Design",)
    _open(page, "spec%3A12", "[data-test=decision-strip]")
    expect(page.page.locator("[data-test=decision-strip]")).to_contain_text("Part of it could not be read")
    expect(page.page.locator("[data-test=approve]")).to_have_count(0)
    _work(page).lost = ()
    page.page.locator("[data-test=not-read] button").first.click()
    expect(page.page.locator("[data-test=approve]")).to_have_count(1)


def test_an_agents_portal_shows_the_command_in_place_of_the_button(page: Page) -> None:
    _work(page).agent = True
    _open(page, "spec%3A12", "[data-test=decision-strip]")
    expect(page.page.locator("[data-test=decision-strip]")).to_contain_text(AGENT)
    expect(page.page.locator("[data-test=approve-cli]")).to_have_text("cq specs record 12 approved --set by=human")
    expect(page.page.locator("[data-test=approve]")).to_have_count(0)
    expect(page.page.locator("[data-test=strip-note]")).to_have_count(1)
    assert violations(page.page) == []
    page.shot("tasks-approve-agent")
    page.page.goto(f"{page.portal.url}/#/tasks/decide")
    expect(page.page.locator("[data-test=approve-how]")).to_contain_text("cq specs record <id> approved")
    expect(page.page.locator("[data-test=decide-approve]")).to_have_count(0)


def _fill(page: Page) -> None:
    page.page.fill("[data-test=capture-title]", "Dry the seeds")
    page.page.fill("[data-test=capture-problem]", "They are wet.")


def test_a_form_sent_twice_in_one_moment_creates_one_spec(page: Page) -> None:
    _open(page, "new", "[data-test=capture-title]")
    _fill(page)
    page.page.evaluate(
        "() => { const f = document.querySelector('.capture-form'); f.requestSubmit(); f.requestSubmit(); }"
    )
    page.page.wait_for_selector("[data-test=notice]:has-text('Created #17')")
    page.page.click("[data-test=capture-open]")  # a form that opens again is another task
    _fill(page)
    page.page.click("[data-test=capture-save]")
    page.page.wait_for_selector("[data-test=notice]:has-text('Created #18')")
    assert [name for name, _ in _work(page).calls] == ["capture", "capture"]


def test_a_refused_capture_keeps_the_form_and_a_lost_one_cannot_be_sent_again(page: Page) -> None:
    said = "The problem has what looks like a secret or a private name, which the store does not keep: take it out."
    _work(page).fail_with = WorkRefusedError("sp-leak", said)
    _open(page, "new", "[data-test=capture-title]")
    _fill(page)
    page.page.click("[data-test=capture-save]")
    expect(page.page.locator(".capture-form [role=alert]")).to_have_text(said)
    page.shot("tasks-capture-refused")
    expect(page.page.locator("[data-test=capture-save]")).to_be_enabled()
    _work(page).fail_with = WorkUnknownError("work-timeout")
    page.page.click("[data-test=capture-save]")
    expect(page.page.locator(".capture-form [role=alert]")).to_contain_text("It is not known whether this was written")
    expect(page.page.locator("[data-test=capture-save]")).to_be_disabled()


def test_a_note_whose_answer_is_lost_is_never_said_to_be_not_done(page: Page) -> None:
    _open(page, "spec%3A12", "[data-test=note-text]")
    _work(page).fail_with = WorkUnknownError("work-timeout")
    page.page.fill("[data-test=note-text]", "The jars are dry.")
    page.page.click("[data-test=note-save]")
    lost = page.page.locator("[data-test=notice-lost]")
    expect(lost).to_contain_text("Not known It is not known whether this was written (work-timeout)")
    expect(lost).not_to_contain_text("Not done")
    lost.locator("button").click()
    expect(lost).to_have_count(0)


def test_a_refused_move_says_why_and_the_card_stays(page: Page) -> None:
    said = "#13 cannot pass #12. The ranking goes by class of service before the rank. Nothing was moved."
    _work(page).fail_with = WorkRefusedError("work-rank-not-honoured", said)
    _open(page, "board", "[data-test=card]")
    page.page.click("[data-test=card][data-id='13'] [data-test=move-up]")
    page.page.click("[data-test=confirm-yes]")
    expect(page.page.locator("[data-test=notice]")).to_contain_text(said)
    cards = page.page.locator("[data-test=column][data-stage=ready] [data-test=card]")
    assert [c.get_attribute("data-id") for c in cards.all()] == ["12", "13"]
    page.shot("tasks-move-refused")
