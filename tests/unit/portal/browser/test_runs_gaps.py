"""The Runs screen says why a figure is not known, what a queue worker stopped, and labels a short run's axis."""

from __future__ import annotations

import json
import re
from datetime import timedelta
from typing import TYPE_CHECKING, Any

import pytest
from playwright.sync_api import expect

from bricksmith.context import ExecutionContext
from bricksmith.ops.events import LAUNCHER_CYCLE, RUN_FINISHED, TASK_FINISHED
from bricksmith.ops.runlog import DEFAULT_PATH, RunLogSink, process_identity
from bricksmith.runner import InMemoryTableIO
from bricksmith.runner.queue import MemoryQueueStore, freeze_plan, run_worker
from tests.unit.portal.browser.test_jobs_runs import Portal
from tests.unit.portal.test_portal_runplan import (
    HARVEST,
    SOAK,
    SPROUT,
    TASKS,
    WEIGH,
    began,
    ended,
    log_run,
    plan_of,
    write_tasks,
)
from tests.unit.portal.test_portal_runs import START

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from playwright.sync_api import Locator

    from tests.fixtures.portal_browser import Page

LATER = START + timedelta(hours=2, minutes=59)
LOST = "— the log may be missing lines"
PORTAL_FIXTURE = "runs_gaps_served"


@pytest.fixture
def runs_gaps_served(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Portal]:
    """The portal over a project with tasks of its own, on a machine with the profile ``free``."""
    (tmp_path / "databrickscfg").write_text("[free]\n", encoding="utf-8")
    monkeypatch.setenv("DATABRICKS_CONFIG_FILE", str(tmp_path / "databrickscfg"))
    started = Portal(tmp_path).start()
    write_tasks(started.project)
    yield started
    started.stop()


def pick(page: Page, task: str) -> Locator:
    """Choose a task and return its detail."""
    page.page.locator(f"[data-task='{task}'] .row-pick").click()
    detail = page.page.locator("[data-test=task-detail]")
    expect(detail.locator("h2")).to_have_text(task)
    return detail


@pytest.mark.parametrize("lost", [False, True])
def test_a_log_that_opens_on_a_later_launcher_cycle_says_what_it_may_miss(
    page: Page, runs_gaps_served: Portal, *, lost: bool
) -> None:
    project = runs_gaps_served.project
    log = project / DEFAULT_PATH
    before = log.read_text(encoding="utf-8")
    cycle = (0, LAUNCHER_CYCLE, {"fields": {"cycle": 7 if lost else 1}})
    log_run(project, "g1", plan_of(project).fingerprint, [cycle, began(5, SOAK, process="shed-1")], start=LATER)
    lines = log.read_text(encoding="utf-8")[len(before) :].splitlines(keepends=True)
    log.write_text(before + "".join(lines[1:]), encoding="utf-8")  # a worker's log has no run_started
    page.sign_in("#/runs/g1")
    detail = pick(page, WEIGH)
    expect(detail.locator("[data-test=actual-start]")).to_have_text(LOST if lost else "—")
    expect(detail.locator("[data-test=attempts]")).to_have_text(LOST if lost else "0")
    expect(page.page.locator(f"[data-task='{WEIGH}'] td.num").first).to_have_text("—" if lost else "0")
    foot = page.page.get_by_text("A dash under Attempts: the log may be missing lines.")
    expect(foot).to_have_count(int(lost))
    page.shot(f"runs-gaps-{'lost' if lost else 'whole'}")
    detail = pick(page, SOAK)
    expect(detail.locator("[data-test=attempts]")).to_have_text("at least 1" if lost else "1")
    assert page.console == []


def test_a_start_whose_time_cannot_be_read_says_so(page: Page, runs_gaps_served: Portal) -> None:
    project = runs_gaps_served.project
    log_run(project, "g1", plan_of(project).fingerprint, [began(5, SOAK), ended(9, SOAK, 4.0)], start=LATER)
    log = project / DEFAULT_PATH
    rows = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    for row in rows:
        if row["run_id"] == "g1" and row["kind"] == "task_started":
            row["time"] = "yesterday"
    log.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    page.sign_in("#/runs/g1")
    detail = pick(page, SOAK)
    expect(detail.locator("[data-test=actual-start]")).to_have_text("— a time in the log cannot be read")
    expect(detail.locator("[data-test=attempts]")).to_have_text("1")


def test_what_a_failure_stopped_shows_for_a_queued_run(page: Page, runs_gaps_served: Portal) -> None:
    project = runs_gaps_served.project
    write_tasks(project, TASKS.replace('ctx.write("sprout", ctx.read("soak"))', 'raise ValueError("no seed")'))
    plan, store = plan_of(project), MemoryQueueStore()
    freeze_plan(plan, store, "queued")
    run_worker(
        plan, store, run_id="queued", project_root=project, execution=ExecutionContext("dev"),
        table_io=InMemoryTableIO(), events=RunLogSink.for_project(project), poll_seconds=0.01, revision="r1",
    )  # fmt: skip
    log = project / DEFAULT_PATH
    log.write_text(log.read_text(encoding="utf-8").replace(process_identity(), "shed-1"), encoding="utf-8")
    page.sign_in("#/runs/queued")
    detail = pick(page, SPROUT)
    expect(detail.locator("[data-test=stopped]")).to_have_text(HARVEST)
    expect(page.page.locator("[data-test=count-blocked]")).to_contain_text("1")
    page.shot("runs-gaps-stopped")
    detail = pick(page, HARVEST)
    expect(detail.locator("[data-test=actual-start]")).to_have_text("—")  # it never started, and the log is whole


def test_a_task_the_queue_gave_up_ends_its_lane_as_an_outline(page: Page, runs_gaps_served: Portal) -> None:
    project = runs_gaps_served.project
    given_up = {"task_id": SOAK, "state": "failed", "attempt": 1, "fields": {"settled_by": "w2"}}
    steps = [began(5, SOAK, process="shed-1"), (60, TASK_FINISHED, given_up)]
    log_run(project, "g1", plan_of(project).fingerprint, steps, start=LATER)
    page.sign_in("#/runs/g1")
    bar = page.page.locator(f"[data-lane-task='{SOAK}']")
    expect(bar).to_have_attribute("data-state", "given-up")
    expect(bar).to_have_class(re.compile("fill-outline"))
    expect(page.page.locator("[data-test=timeline-legend]")).to_contain_text(
        "given up by the queue; when its worker stopped is not recorded"
    )
    expect(page.page.locator("[data-test=idle]")).to_have_text("not known")
    expect(pick(page, SOAK)).to_contain_text("Actual durationat most 55s")
    expect(page.page.locator(f"[data-task='{SOAK}'] td.num").last).to_have_text("at most 55s · 1m 0s")
    page.shot("runs-gaps-given-up")


@pytest.mark.parametrize("length", [0.05, 0.3, 1.0, 2.0, 3.4, 5.9, 6.0, 7.5, 59.7, 61.0, 3700.0])
def test_no_two_labels_of_a_time_axis_read_the_same(page: Page, runs_gaps_served: Portal, length: float) -> None:
    project = runs_gaps_served.project
    fingerprint = plan_of(project).fingerprint
    end = {"task_id": SOAK, "attempt": 1, "state": "succeeded", "seconds": length}
    steps: list[Any] = [began(0, SOAK, process="shed-1"), (length, TASK_FINISHED, end)]
    steps.append((length, RUN_FINISHED, {"state": "succeeded"}))
    log_run(project, "short", fingerprint, steps, start=START + timedelta(hours=1), tasks=1)
    page.sign_in("#/runs/short")
    ticks = page.page.locator(".lane-ticks span")
    expect(ticks).to_have_count(7)
    labels = ticks.all_text_contents()
    assert len(set(labels)) == 7, labels
    if length == 1.0:
        assert labels == ["0.0s", "0.2s", "0.3s", "0.5s", "0.7s", "0.8s", "1.0s"]
        page.shot("runs-gaps-axis-workers")
    page.page.locator("[data-test=timeline-view]").get_by_text("Against the plan").click()
    expect(page.page.locator("[data-test=timeline] canvas")).to_have_count(1)
    drawn = page.page.evaluate(
        "() => window.echarts.getInstanceByDom(document.querySelector('[data-test=timeline]')).getModel()"
        ".getComponent('xAxis').axis.getViewLabels().map((l) => l.formattedLabel)"
    )
    assert len(drawn) > 1
    assert len(set(drawn)) == len(drawn), drawn
    if length == 1.0:
        page.shot("runs-gaps-axis-plan")


def test_a_run_log_that_cannot_be_read_says_so_and_keeps_what_was_read(page: Page, runs_gaps_served: Portal) -> None:
    log = runs_gaps_served.project / DEFAULT_PATH
    page.sign_in("#/runs")
    expect(page.page.locator("[data-test=run-id]")).to_be_visible()
    kept = log.rename(log.with_name("kept.jsonl"))
    log.mkdir()
    page.page.click("[data-test=refresh]")
    said = page.page.get_by_text("the run log could not be read (IsADirectoryError)")
    expect(said.first).to_be_visible()
    expect(page.page.locator("[data-test=run-id]")).to_be_visible()  # the last read stays, and is said to be old
    page.page.reload()
    page.ready()
    expect(said.first).to_be_visible()
    expect(page.page.get_by_text("No run recorded yet")).to_have_count(0)
    page.shot("runs-gaps-unreadable")
    log.rmdir()
    kept.rename(log)
