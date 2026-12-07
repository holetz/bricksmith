"""A queue task past its ceiling is retried only after its attempt stopped; otherwise the worker process exits."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest

from bricksmith.runner import InMemoryTableIO
from bricksmith.runner.ceiling import CeilingPolicy, TaskCeilings
from bricksmith.runner.queue import (
    BLOCKED,
    CLAIMED,
    EXIT_TASK_STILL_RUNNING,
    FAILED,
    SUCCEEDED,
    TASK_TIMEOUT,
    MemoryQueueStore,
    TaskStillRunningError,
    WorkerSummary,
    freeze_plan,
)
from tests.unit.execution.test_task_queue import plan_of, runs, task_file, tid, work, write_project

if TYPE_CHECKING:
    from pathlib import Path

    from bricksmith.plan import Plan

LOG = "Path(__file__).parents[3].joinpath('runs.log')"
CANCEL = "Path(__file__).parents[3].joinpath('cancel')"


def cooperative(name: str, pause: float) -> str:
    """A task that logs its start, stops early (raising) when the cancel file appears, else logs its end."""
    return "\n".join([
        f"class {name.title()}(Task):",
        f"    outputs = '{name}_t'",
        "",
        "    def run(self, ctx):",
        f"        with {LOG}.open('a') as log:",
        f"            log.write('start-{name}\\n')",
        "        end = time.monotonic() + " + repr(pause),
        "        while time.monotonic() < end:",
        f"            if {CANCEL}.exists():",
        f"                {CANCEL}.unlink()",
        f"                with {LOG}.open('a') as log:",
        f"                    log.write('cancelled-{name}\\n')",
        "                raise RuntimeError('cancelled')",
        "            time.sleep(0.01)",
        f"        with {LOG}.open('a') as log:",
        f"            log.write('end-{name}\\n')",
        f"        ctx.write('{name}_t', 1)",
        "",
    ])  # fmt: skip


def ceilings(**policy: float) -> TaskCeilings:
    return TaskCeilings(CeilingPolicy(**{"minimum_seconds": 0.01, "stop_grace_seconds": 0.5, **policy}))  # type: ignore[arg-type]


class Exited(Exception):  # noqa: N818 - stands for the process exit
    """Raised by the injected process exit."""

    def __init__(self, code: int) -> None:
        super().__init__(code)
        self.code = code


def exit_raising(code: int) -> None:
    raise Exited(code)


def queued(root: Path) -> tuple[Plan, MemoryQueueStore]:
    plan = plan_of(root)
    store = MemoryQueueStore()
    freeze_plan(plan, store, "run-1")
    return plan, store


def canceller(root: Path) -> object:
    return lambda _task_id: (root / "cancel").touch()


def test_a_task_that_ignores_cancellation_never_gets_a_second_attempt_in_the_process(tmp_path: Path) -> None:
    root = write_project(tmp_path, {"a": task_file("a", pause=1.5)})
    plan, store = queued(root)
    cancelled: list[str] = []

    with pytest.raises(Exited) as exited:
        work(
            plan, store, root, InMemoryTableIO(), ceilings=ceilings(floor_seconds=0.2, stop_grace_seconds=0.2),
            cancel=cancelled.append, exit_process=exit_raising,
        )  # fmt: skip

    assert exited.value.code == EXIT_TASK_STILL_RUNNING == 75
    assert cancelled == [tid("a")]
    assert runs(root) == ["a"]
    row = store.rows("run-1")[0]
    assert (row.state, row.claims) == (CLAIMED, 1)


def test_a_worker_whose_exit_returns_refuses_to_claim_again(tmp_path: Path) -> None:
    root = write_project(tmp_path, {"a": task_file("a", pause=1.5), "b": task_file("b")})
    plan, store = queued(root)
    codes: list[int] = []

    with pytest.raises(TaskStillRunningError):
        work(
            plan, store, root, InMemoryTableIO(), ceilings=ceilings(floor_seconds=0.2, stop_grace_seconds=0.2),
            exit_process=codes.append,
        )  # fmt: skip

    assert codes == [EXIT_TASK_STILL_RUNNING]
    assert runs(root) == ["a"]
    assert [r.claims for r in store.rows("run-1")] == [1, 0]


def test_the_attempt_after_a_timeout_starts_after_the_first_stopped_and_gets_a_larger_ceiling(tmp_path: Path) -> None:
    root = write_project(tmp_path, {"a": cooperative("a", pause=1.0)})
    plan, store = queued(root)

    summary = work(
        plan, store, root, InMemoryTableIO(), ceilings=ceilings(floor_seconds=0.4, escalation=4.0),
        cancel=canceller(root), exit_process=exit_raising,
    )  # fmt: skip

    assert runs(root) == ["start-a", "cancelled-a", "start-a", "end-a"]
    assert summary == WorkerSummary(summary.worker_id, ran=(tid("a"),), timed_out=(tid("a"),))
    row = store.rows("run-1")[0]
    assert (row.state, row.claims) == (SUCCEEDED, 2)


def test_a_task_that_keeps_timing_out_fails_after_its_last_attempt_and_blocks_its_dependents(tmp_path: Path) -> None:
    root = write_project(tmp_path, {"a": cooperative("a", pause=5.0), "b": task_file("b", "a")})
    plan, store = queued(root)

    summary = work(
        plan, store, root, InMemoryTableIO(), ceilings=ceilings(floor_seconds=0.1, max_attempts=2),
        cancel=canceller(root), exit_process=exit_raising,
    )  # fmt: skip

    assert runs(root) == ["start-a", "cancelled-a", "start-a", "cancelled-a"]
    first, second = store.rows("run-1")
    assert (first.state, first.claims, second.state) == (FAILED, 2, BLOCKED)
    result = json.loads(first.result)
    assert result["error"]["code"] == TASK_TIMEOUT
    assert result["reason"] == "timed out after 0.2 s on attempt 2"
    assert summary.timed_out == (tid("a"), tid("a"))


def test_a_claim_past_the_last_attempt_fails_without_running(tmp_path: Path) -> None:
    root = write_project(tmp_path, {"a": task_file("a")})
    plan, store = queued(root)
    row = store.rows("run-1")[0]
    store.claim(row, now=0.0, owner="gone-1", fence="f1", lease_until=0.0)
    store.claim(row, now=1.0, owner="gone-2", fence="f2", lease_until=0.0)

    summary = work(plan, store, root, InMemoryTableIO(), ceilings=ceilings(max_attempts=2), exit_process=exit_raising)

    assert runs(root) == []
    stored = store.rows("run-1")[0]
    assert (stored.state, stored.claims) == (FAILED, 3)
    assert json.loads(stored.result)["error"]["code"] == TASK_TIMEOUT
    assert summary.timed_out == (tid("a"),)


def test_a_task_within_its_ceiling_runs_once(tmp_path: Path) -> None:
    root = write_project(tmp_path, {"a": task_file("a")})
    plan, store = queued(root)

    summary = work(plan, store, root, InMemoryTableIO(), ceilings=ceilings(floor_seconds=30.0))

    assert runs(root) == ["a"]
    assert summary.ran == (tid("a"),)
    assert summary.timed_out == ()
