"""Run now and Repair in Chromium: a confirmation showing the exact command, the started run, and read-only refusal."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

import pytest
from playwright.sync_api import expect

from tests.unit.portal.browser.test_jobs_runs import Portal
from tests.unit.portal.browser.test_jobs_runs import jobs_runs_frozen_now as frozen_now

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from tests.fixtures.portal_browser import Page

__all__ = ["frozen_now"]  # the autouse clock pin, re-exported so pytest applies it here too


@pytest.fixture
def read_only() -> bool:
    """A writable portal unless a test parametrizes ``read_only``."""
    return False


@pytest.fixture
def jobs_runs_writes_served(tmp_path: Path, read_only: bool) -> Iterator[Portal]:  # noqa: FBT001 - a fixture value
    """The portal over the fakes."""
    started = Portal(tmp_path, read_only=read_only).start()
    yield started
    started.stop()


PORTAL_FIXTURE = "jobs_runs_writes_portal"  # the portal the shared ``page`` fixture signs in to


@pytest.fixture
def jobs_runs_writes_portal(jobs_runs_writes_served: Portal) -> Portal:
    """Alias the portal as the ``portal`` the shared ``page`` fixture signs in to."""
    return jobs_runs_writes_served


def said(message: str) -> re.Pattern[str]:
    """Return the whole text of a notice: its own "Done", exactly ``message`` and the button that closes it."""
    return re.compile(rf"^\s*Done\s+{re.escape(message)}\s*\u00d7\s*$")


def test_run_now_asks_with_the_command_then_starts_the_run(page: Page, jobs_runs_writes_served: Portal) -> None:
    page.sign_in("#/jobs")
    page.page.wait_for_selector("[data-test=jobs-table]")
    page.page.locator("[data-test=detail] [data-test=run-now]").click()
    confirm = page.page.locator("[data-test=confirm]")
    expect(confirm).to_be_visible()
    expect(confirm.locator("h2")).to_have_text("Run Daily load now?", use_inner_text=True)
    expect(page.page.locator("[data-test=confirm-command]")).to_have_text(
        "databricks jobs run-now 1 --profile free", use_inner_text=True
    )
    assert jobs_runs_writes_served.fake.started == []  # nothing starts before the person confirms
    page.page.locator("[data-test=confirm-cancel]").click()
    expect(confirm).to_have_count(0)
    assert jobs_runs_writes_served.fake.started == []
    page.page.locator("[data-test=detail] [data-test=run-now]").click()
    page.page.locator("[data-test=confirm-go]").click()
    expect(page.page.locator("[data-test=outcome]")).to_have_text(said("Run 99 of job 1 started."), use_inner_text=True)
    assert jobs_runs_writes_served.fake.started == [("run-now", 1)]
    page.page.locator("[data-test=run-selected]").click()  # the head action asks the same question
    expect(page.page.locator("[data-test=confirm-cancel]")).to_be_focused()  # the dialog is listening
    page.page.keyboard.press("Escape")
    expect(confirm).to_have_count(0)
    assert jobs_runs_writes_served.fake.started == [("run-now", 1)]
    page.shot("portal-jobs-run-now")
    assert page.console == []


def test_repair_asks_with_the_repair_command_then_starts_it(page: Page, jobs_runs_writes_served: Portal) -> None:
    page.sign_in("#/jobs")
    repair = page.page.locator("[data-test=runs] [data-test=repair]")
    expect(repair).to_have_count(1)
    repair.click()
    expect(page.page.locator("[data-test=confirm] h2")).to_have_text(
        "Repair run 11 of Daily load?", use_inner_text=True
    )
    command = page.page.locator("[data-test=confirm-command]").inner_text()
    assert command == "databricks jobs repair-run 11 --rerun-all-failed-tasks --profile free"
    page.page.locator("[data-test=confirm-go]").click()
    expect(page.page.locator("[data-test=outcome]")).to_have_text(
        said("Repair 7 of run 11 started."), use_inner_text=True
    )
    assert jobs_runs_writes_served.fake.started == [("repair", 11)]
    assert page.console == []


@pytest.mark.parametrize("read_only", [True])
def test_a_read_only_portal_offers_no_button_and_starts_nothing(page: Page, jobs_runs_writes_served: Portal) -> None:
    page.sign_in("#/jobs")
    page.page.wait_for_selector("[data-test=jobs-table]")
    page.page.wait_for_load_state("networkidle")  # /api/panels has answered: the absence is the mode, not a wait
    expect(page.page.locator("[data-test=run-now]")).to_have_count(0)
    expect(page.page.locator("[data-test=repair]")).to_have_count(0)
    expect(page.page.locator("[data-test=run-selected]")).to_have_count(0)
    expect(page.page.locator("[data-test=command]")).to_have_text("databricks jobs run-now 1 --profile free")
    assert jobs_runs_writes_served.fake.started == []
    assert page.console == []
