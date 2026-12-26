"""The frame over what was not read: a notice is listed and never counted, and Home's footer has the worst state."""

from __future__ import annotations

import re
import threading
from typing import TYPE_CHECKING

import pytest
from playwright.sync_api import expect

from bricksmith.portal.panels.runs import TRACES, Runs
from tests.unit.portal.browser.test_read_outcomes import Bench, Greenhouse, Half

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from bricksmith.portal.panel import PortalContext, Summary
    from tests.fixtures.portal_browser import Page

PORTAL_FIXTURE = "bed"  # the portal the shared ``page`` fixture signs in to
pytestmark = pytest.mark.usefixtures("bed")
UNKNOWN = "Notices: how many wait is not known, 1 panel read in part"
FOOTER = "[data-test=screen-footer] [data-state]"


@pytest.fixture
def bed(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[Greenhouse]:
    started = Greenhouse(tmp_path, request.param()).start()
    yield started  # type: ignore[misc]
    started.stop()


@pytest.mark.parametrize("bed", [lambda: [Runs()]], indirect=True)
def test_a_notice_alone_is_listed_as_not_read_and_leaves_the_count_unknown(page: Page, tmp_path: Path) -> None:
    traces = tmp_path / "greenhouse" / TRACES  # the Runs panel itself, over a trace file that does not validate
    traces.mkdir(parents=True)
    (traces / "broken.json").write_text('{"run_id": "x", "tasks": [{"id": "a", "state": "?"}]}', "utf-8")
    page.sign_in()
    bell = page.page.locator("[data-test=notices]")
    expect(bell).to_have_attribute("aria-label", UNKNOWN)
    expect(bell.locator(".top-count")).to_have_text("?")
    badge = page.page.locator(".nav-group a[data-panel=runs] .count")
    expect(badge).to_have_text("?")
    expect(badge).to_have_attribute("aria-label", "how many wait for a person is not known")
    queue = page.page.locator("[data-test=queue]")
    expect(queue.locator(".queue li")).to_have_count(1)
    expect(queue.locator(".queue li")).to_contain_text("Not read")
    expect(queue.locator("[data-test=queue-count]")).to_have_count(0)
    expect(page.page.locator("[data-test=greeting-line]")).to_contain_text("could not be read in full")
    expect(page.page.locator(FOOTER)).to_have_attribute("data-state", "unknown")
    bell.click()
    menu = page.page.locator("[data-test=notices-menu]")
    expect(menu.locator("a").first).to_contain_text("not read")
    expect(menu.locator(".menu-all")).to_have_text("See everything that was read")
    assert not re.search(
        r"nothing waits|\d items? (waiting|wait)", page.page.locator("body").inner_text(), re.IGNORECASE
    )
    fold = page.page.locator(".nav-group[data-section=engineering] .nav-label")
    page.page.keyboard.press("Escape")
    page.page.click(".nav-group a[data-panel=home]")
    fold.click()
    expect(fold.locator(".count")).to_have_text("?")
    assert page.console == []


@pytest.mark.parametrize("bed", [lambda: [Bench("seeds", "attention", 8), Half("climate")]], indirect=True)
def test_a_notice_keeps_its_row_in_the_menu_after_more_than_six_items(page: Page) -> None:
    page.sign_in()
    page.page.click("[data-test=notices]")
    menu = page.page.locator("[data-test=notices-menu]")
    expect(menu.locator("a:not(.menu-all)")).to_have_count(7)
    expect(menu.locator("a:not(.menu-all)").last).to_contain_text("vents not read")
    expect(menu.locator(".menu-all")).to_have_text("See everything that was read (8)")
    expect(page.page.locator("[data-test=notices] .top-count")).to_have_text("8+")


@pytest.mark.parametrize(
    ("bed", "state"),
    [
        (lambda: [Bench("seeds"), Bench("climate", "critical")], "critical"),
        (lambda: [Bench("seeds"), Bench("climate", "running")], "running"),
        (lambda: [Bench("seeds"), Bench("climate", "unknown")], "unknown"),
        (lambda: [Bench("seeds", "attention"), Bench("climate", "unknown")], "attention"),
    ],
    indirect=["bed"],
)
def test_the_footer_of_home_is_the_heaviest_state_of_the_panels(page: Page, state: str) -> None:
    page.sign_in()
    expect(page.page.locator("[data-test=greeting-line]")).to_contain_text("nothing waits for you")
    expect(page.page.locator(FOOTER)).to_have_attribute("data-state", state)
    page.page.click(".nav-group a[data-panel=seeds]")  # another screen keeps its own state
    expect(page.page.locator(FOOTER)).to_have_attribute("data-state", "attention" if state == "attention" else "ok")


class Late(Bench):
    """A panel whose first summary does not end until ``gate`` opens."""

    gate = threading.Event()

    def summary(self, ctx: PortalContext) -> Summary:
        self.gate.wait(30)
        return super().summary(ctx)


@pytest.mark.parametrize("bed", [lambda: [Bench("seeds", "critical"), Late("climate")]], indirect=True)
def test_the_footer_of_home_is_not_known_while_a_panel_has_not_answered(page: Page) -> None:
    Late.gate.clear()
    try:
        page.sign_in()
        expect(page.page.locator("[data-test=queue]")).to_be_visible()
        expect(page.page.locator(FOOTER)).to_have_attribute("data-state", "unknown")
        Late.gate.set()
        expect(page.page.locator(FOOTER)).to_have_attribute("data-state", "critical", timeout=15_000)
    finally:
        Late.gate.set()


@pytest.mark.parametrize(
    ("bed", "before", "after"),
    [
        (lambda: [Bench("seeds", "critical")], "critical", "critical"),
        (lambda: [Bench("seeds", "running")], "running", "running"),
        (lambda: [Bench("seeds")], "ok", "unknown"),
    ],
    indirect=["bed"],
)
def test_the_footer_of_home_after_a_refresh_that_fails(page: Page, before: str, after: str) -> None:
    page.sign_in()
    expect(page.page.locator(FOOTER)).to_have_attribute("data-state", before)
    page.page.route("**/api/panels", lambda route: route.fulfill(status=503, body='{"error": "the read failed"}'))
    page.page.click("[data-test=refresh]")
    expect(page.page.locator("[data-test=home] [data-test=behind]").first).to_be_visible()
    expect(page.page.locator(FOOTER)).to_have_attribute("data-state", after)
