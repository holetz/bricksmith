"""The launcher numbers its cycles, so a run log whose first cycle is above 1 lost its start."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest

from bricksmith.ops.events import EVENT_VERSION, LAUNCHER_CYCLE, RUN_FINISHED, TASK_FINISHED, TASK_STARTED, RunEvents
from bricksmith.ops.runlog import RunLogSink, RunRecord, parse_runs
from bricksmith.plan import Plan, PlanEntry, Selection
from bricksmith.runner.launcher import ClassPolicy, LauncherSettings, PoolWorker, run_launcher
from bricksmith.runner.queue import SUCCEEDED, MemoryQueueStore, freeze_plan

if TYPE_CHECKING:
    from pathlib import Path

RUN = "run-1"


class OneWorker:
    """A pool whose workers exist only as ids."""

    def __init__(self) -> None:
        """Start with no worker."""
        self.running: dict[str, PoolWorker] = {}

    def workers(self) -> list[PoolWorker]:
        """Return the workers started and not stopped."""
        return list(self.running.values())

    def start(self, worker_class: str) -> str:
        """Start the one worker."""
        self.running["w1"] = PoolWorker("w1", worker_class, 0.0)
        return "w1"

    def stop(self, worker_id: str) -> None:
        """Forget the worker."""
        self.running.pop(worker_id, None)


def launched(root: Path) -> list[str]:
    """Run the launcher over a queue of one task its worker takes four cycles to end; return the lines of the log."""
    plan = Plan(Selection(), "g", (PlanEntry("a", "run", "selected", "root", "task", "x.py", "X"),))
    store, sink = MemoryQueueStore(), RunLogSink.for_project(root)
    freeze_plan(plan, store, RUN)
    events = RunEvents(sink, plan.fingerprint, run_id=RUN)
    waits = [0]

    def wait(_seconds: float) -> None:
        waits[0] += 1
        row = store.rows(RUN)[0]
        if waits[0] == 1:
            store.claim(row, now=0.0, owner="w1", fence="f", lease_until=99.0)
            events.emit(TASK_STARTED, task_id="a", attempt=1, fields={"process": "shed-1"})
        elif waits[0] == 4:
            events.emit(TASK_FINISHED, task_id="a", attempt=1, state=SUCCEEDED, seconds=1.0)
            store.finish(row, fence="f", state=SUCCEEDED, result="{}", now=1.0)

    run_launcher(
        plan, store, OneWorker(), run_id=RUN, settings=LauncherSettings(10.0, default=ClassPolicy()),
        durations={"a": 60.0}, poll_seconds=0, clock=lambda: 0.0, wait=wait, events=events,
    )  # fmt: skip
    return sink.path.read_text(encoding="utf-8").splitlines()


def run_of(lines: list[str]) -> RunRecord:
    return parse_runs(lines).runs[0]


def test_a_whole_log_is_not_late(tmp_path: Path) -> None:
    lines = launched(tmp_path)
    kinds = [json.loads(line)["kind"] for line in lines]
    assert kinds == [LAUNCHER_CYCLE, TASK_STARTED, *[LAUNCHER_CYCLE] * 3, TASK_FINISHED]
    run = run_of(lines)
    assert (run.late, run.incomplete, run.tasks["a"].at_least) == (False, False, False)


@pytest.mark.parametrize("lost", [1, 2])
def test_a_log_that_opens_on_a_later_cycle_lost_its_start(tmp_path: Path, lost: int) -> None:
    """With one line lost the log opens on a first attempt, which alone reads as a start."""
    lines = launched(tmp_path)[lost:]
    run = run_of(lines)
    assert (run.late, run.incomplete, run.tasks["a"].at_least) == (True, True, True)


def test_a_log_with_no_task_left_still_says_it_lost_its_start(tmp_path: Path) -> None:
    run = run_of(launched(tmp_path)[2:3])
    assert (run.late, run.incomplete, run.tasks) == (True, True, {})


def test_a_second_launcher_counts_from_one_again(tmp_path: Path) -> None:
    lines = launched(tmp_path)
    assert run_of(lines + lines).late is False
    assert run_of([lines[0], *lines[2:]]).late is True  # the end of a task with no start
    assert run_of([lines[0], lines[2]]).late is None  # cycles 1 and 2: nothing was lost, and no task says it


def test_a_log_written_before_the_numbers_says_nothing_of_its_start(tmp_path: Path) -> None:
    lines = []
    for line in launched(tmp_path):
        data = json.loads(line)
        data.get("fields", {}).pop("cycle", None)
        lines.append(json.dumps(data))
    assert run_of(lines).late is False
    assert run_of(lines[2:3]).late is None  # it opens on a cycle, as an older log may: not known, so not said
    assert run_of(lines[1:]).late is False


@pytest.mark.parametrize("number", ["7", True, None, 0])
def test_a_number_that_is_none_tells_nothing(number: object) -> None:
    line = json.dumps({"kind": LAUNCHER_CYCLE, "run_id": RUN, "fields": {"cycle": number}})
    assert run_of([line]).late is None


def test_the_number_is_an_addition_the_event_version_stays(tmp_path: Path) -> None:
    lines = launched(tmp_path)
    assert EVENT_VERSION == 1
    assert {json.loads(line)["version"] for line in lines} == {1}
    end = json.dumps({"kind": RUN_FINISHED, "run_id": RUN, "state": SUCCEEDED, "time": "2026-03-04T08:00:00+00:00"})
    whole, bare = run_of([*lines, end]), run_of([*(x for x in lines if LAUNCHER_CYCLE not in x), end])
    assert {**whole.payload(), "started": ""} == {**bare.payload(), "started": ""}  # the history has no new key


@pytest.mark.parametrize("fields", ["7", [7], None, {"cycle": "7"}, {"cycle": None}])
def test_a_cycle_with_no_number_to_read_says_nothing(fields: object) -> None:
    line = json.dumps({"run_id": "r", "kind": LAUNCHER_CYCLE, "time": "2026-12-26T01:00:00+00:00", "fields": fields})
    log = parse_runs([line])
    assert [(run.late, run.incomplete) for run in log.runs] == [(None, False)]
    assert log.skipped == 0
