"""The forms of Genie, Models and Quality in Chromium: sent again after a lost answer, they write once."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
from playwright.sync_api import expect

from tests.unit.portal.browser.test_genie import GenieHarness
from tests.unit.portal.browser.test_models import ModelsHarness
from tests.unit.portal.browser.test_quality import QualityHarness

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from playwright.sync_api import Route

    from tests.fixtures.portal_browser import Page

PORTAL_FIXTURE = "forms_portal"  # the portal the shared ``page`` fixture signs in to


@pytest.fixture
def forms_portal(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[Any]:
    """Start the portal of the screen a test names."""
    started = request.param(tmp_path).start()
    yield started
    started.stop()


def _lose_the_first_answer(page: Page, path: str) -> None:
    """Let the first write of ``path`` reach the server and never answer the screen."""
    lost: list[str] = []

    def lose_the_first(route: Route) -> None:
        if route.request.method == "POST" and not lost:
            lost.append(route.request.url)
            route.fetch()  # the server writes, and its answer never arrives
            route.abort()
        else:
            route.continue_()

    page.page.route(f"**{path}", lose_the_first)


@pytest.mark.parametrize("forms_portal", [GenieHarness], indirect=True)
def test_a_triage_whose_answer_was_lost_is_written_once_and_a_changed_one_again(
    page: Page, forms_portal: GenieHarness
) -> None:
    page.sign_in("#/genie/conversations")
    page.page.wait_for_selector("[data-test=triage-form]")
    _lose_the_first_answer(page, "/api/panels/genie/triage")
    page.page.select_option("[data-test=triage-class]", "join")
    page.page.select_option("[data-test=triage-decision]", "fix")
    page.page.click("[data-test=triage-save]")
    page.page.wait_for_selector("[data-test=triage-notice][role=alert]")
    page.page.click("[data-test=triage-save]")
    page.page.wait_for_selector("[data-test=triage-notice]:has-text('spec #321 captured')")
    assert len(forms_portal.work.captured) == 1
    page.page.fill("[data-test=triage-note]", "Another note.")
    with page.page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith("/genie/triage")) as saved:
        page.page.click("[data-test=triage-save]")
    assert saved.value.ok
    expect(page.page.locator("[data-test=triaged]")).to_contain_text("spec #321", use_inner_text=True)
    assert len(forms_portal.work.captured) == 2


@pytest.mark.parametrize("forms_portal", [ModelsHarness], indirect=True)
def test_a_review_whose_answer_was_lost_is_captured_once_and_a_new_form_again(
    page: Page, forms_portal: ModelsHarness
) -> None:
    page.sign_in("#/models")
    page.page.click("[data-test=review-open]")
    _lose_the_first_answer(page, "/api/panels/models/review")
    page.page.fill("[data-test=review-reason]", "drift in June")
    page.page.click("[data-test=review-send]")
    page.page.wait_for_selector("[data-test=review-error]")
    page.page.click("[data-test=review-send]")
    page.page.wait_for_selector("[data-test=review-note]:has-text('spec #301')")
    assert len(forms_portal.work.calls) == 1
    page.page.click("[data-test=review-open]")  # the same words in a form opened again are another request
    page.page.fill("[data-test=review-reason]", "drift in June")
    page.page.click("[data-test=review-send]")
    page.page.wait_for_selector("[data-test=review-open]")
    assert len(forms_portal.work.calls) == 2


@pytest.mark.parametrize("forms_portal", [QualityHarness], indirect=True)
def test_a_gap_asked_again_after_a_lost_answer_is_captured_once(page: Page, forms_portal: QualityHarness) -> None:
    button = "[data-test=gap][data-id=c1] [data-test=gap-spec]"
    page.sign_in("#/quality")
    page.page.wait_for_selector(button)
    _lose_the_first_answer(page, "/api/panels/quality/gap-spec")
    page.page.click(button)
    page.page.wait_for_selector("[data-test=gap-note][role=alert]")
    page.page.click("[data-test=grid-row][data-name=timeliness] button")
    page.page.click("[data-test=grid-row][data-name=completeness] button")
    page.page.click(button)
    page.page.wait_for_selector("[data-test=gap-note]:has-text('spec #301')")
    assert len(forms_portal.work.calls) == 1
    page.page.click("[data-test=grid-row][data-name=traceability] button")
    answered: list[int] = []
    page.page.on("response", lambda r: answered.append(r.status) if r.url.endswith("/quality/gap-spec") else None)
    # two clicks in one turn of the page, before it draws the button as busy
    page.page.eval_on_selector(
        "[data-test=gap][data-kind=uncovered] [data-test=gap-spec]", "b => { b.click(); b.click(); }"
    )
    page.page.wait_for_selector("[data-test=gap][data-kind=uncovered] [data-test=gap-note]:has-text('spec #301')")
    while len(answered) < 2:
        page.page.wait_for_timeout(20)
    assert (answered, len(forms_portal.work.calls)) == ([200, 200], 2)
