"""A task the queue ends itself has one ``task_finished``, logged by the worker whose write the store confirmed."""

from __future__ import annotations

import json
import threading
from dataclasses import replace
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.ops.events import EVENT_VERSION, TASK_FINISHED
from bricksmith.ops.runlog import GIVEN_UP, RunLogSink, RunRecord, read_runs
from bricksmith.runner import InMemoryTableIO
from bricksmith.runner.queue import (
    ATTEMPTS_EXHAUSTED,
    BLOCKED,
    FAILED,
    PENDING,
    SUCCEEDED,
    SUSPECT,
    SUSPECT_LOST,
    TASK_TIMEOUT,
    AttemptBudget,
    MemoryQueueStore,
    QueueRow,
    freeze_plan,
    queue_report,
)
from tests.unit.execution.test_queue_suspect import lose_twice, row_of
from tests.unit.execution.test_queue_timeout import canceller, ceilings, cooperative, exit_raising
from tests.unit.execution.test_task_queue import (
    diamond,
    in_threads,
    plan_of,
    runs,
    task_file,
    tid,
    work,
    write_project,
)

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

    from bricksmith.plan import Plan


def queued(root: Path, store: MemoryQueueStore | None = None) -> tuple[Plan, MemoryQueueStore]:
    plan, store = plan_of(root), store or MemoryQueueStore()
    freeze_plan(plan, store, "run-1")
    return plan, store


def logged(root: Path) -> RunRecord:
    log = read_runs(RunLogSink.for_project(root).path)
    assert log.skipped == 0
    return log.runs[0]


def ends(root: Path, name: str) -> list[dict[str, Any]]:
    """Return the ``task_finished`` lines of a task."""
    path = RunLogSink.for_project(root).path
    lines = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []
    return [e for e in lines if e["kind"] == TASK_FINISHED and e["task_id"] == tid(name)]


def lose_as_suspect(store: MemoryQueueStore, name: str) -> None:
    """Three workers claim the row and vanish: it is a suspect whose claim is lost again."""
    lose_twice(store, name)
    row = row_of(store, name)
    changes = {"state": SUSPECT, "suspect": True, "reclaims": 2, "owner": "", "token": "", "lease_until": 0.0}
    store.mark(row, changes=changes, now=4.0)
    store.claim(row_of(store, name), now=5.0, owner="gone-3", fence="f3", lease_until=6.0)


def test_what_a_failure_stopped_is_in_the_log_of_a_queued_run(tmp_path: Path) -> None:
    root = diamond(tmp_path, fail="a")
    plan, store = queued(root)

    work(plan, store, root, InMemoryTableIO(), worker_id="w1", events=RunLogSink.for_project(root))

    run = logged(root)
    assert {t: r.state for t, r in run.tasks.items()} == {
        tid("a"): FAILED, tid("b"): BLOCKED, tid("c"): BLOCKED, tid("d"): BLOCKED,
    }  # fmt: skip
    assert run.tasks[tid("a")].blocks == (tid("b"), tid("c"), tid("d"))
    assert (run.late, run.incomplete) == (False, False)
    (end,) = ends(root, "d")
    assert set(end["fields"]["blocked_by"]) == {tid("b"), tid("c")}
    assert (end["version"], end["attempt"], end["fields"]["settled_by"]) == (EVENT_VERSION, 0, "w1")
    assert "seconds" not in end
    assert end["targets"] == ["main.flow.d_t"]


@pytest.mark.parametrize("ended", ["blocked", "suspect"])
def test_two_workers_settling_one_task_at_the_same_instant_log_it_once(tmp_path: Path, ended: str) -> None:
    """Both read the row before either writes, and their clocks agree: only the stamp tells whose write it was."""
    root = write_project(tmp_path, {"a": task_file("a"), "b": task_file("b", "a")})
    together = threading.Barrier(2, timeout=30)

    class Racing(MemoryQueueStore):
        first = threading.local()

        def _meet(self) -> None:
            if not getattr(self.first, "done", False):
                self.first.done = True
                together.wait()

        def settle(self, row: QueueRow, *, state: str, result: str, now: float) -> None:
            self._meet()
            super().settle(row, state=state, result=result, now=now)

        def mark(self, row: QueueRow, *, changes: Mapping[str, object], now: float) -> None:
            if changes["state"] == FAILED:
                self._meet()
            super().mark(row, changes=changes, now=now)

    plan, store = queued(root, Racing())
    if ended == "blocked":
        store.claim(row_of(store, "a"), now=0.0, owner="gone", fence="f", lease_until=1.0)
        store.finish(row_of(store, "a"), fence="f", state=FAILED, result="{}", now=0.0)
    else:
        lose_as_suspect(store, "a")
    sink = RunLogSink.for_project(root)

    in_threads(*[
        lambda w=w: work(plan, store, root, InMemoryTableIO(), worker_id=w, events=sink, clock=lambda: 20.0)
        for w in ("w1", "w2")
    ])  # fmt: skip

    assert {r.state for r in store.rows("run-1")} == {FAILED, BLOCKED}
    assert len(ends(root, "b")) == 1
    assert len(ends(root, "a")) == (ended == "suspect")


def test_a_write_another_worker_won_is_not_logged_by_this_one(tmp_path: Path) -> None:
    root = write_project(tmp_path, {"a": task_file("a", fail=True), "b": task_file("b", "a")})

    class Beaten(MemoryQueueStore):
        def settle(self, row: QueueRow, *, state: str, result: str, now: float) -> None:
            super().settle(row, state=state, result=json.dumps({**json.loads(result), "stamp": "of another"}), now=now)
            super().settle(row, state=state, result=result, now=now)

    plan, store = queued(root, Beaten())
    work(plan, store, root, InMemoryTableIO(), events=RunLogSink.for_project(root))
    assert row_of(store, "b").state == BLOCKED
    assert ends(root, "b") == []


def test_a_store_that_does_not_confirm_the_write_leaves_no_event(tmp_path: Path) -> None:
    root = write_project(tmp_path, {"a": task_file("a", fail=True), "b": task_file("b", "a")})

    class Silent(MemoryQueueStore):
        written = False
        run_gone = "the store went away"

        def settle(self, row: QueueRow, *, state: str, result: str, now: float) -> None:
            super().settle(row, state=state, result=result, now=now)
            self.written = True

        def rows(self, run_id: str) -> list[QueueRow]:
            if self.written:
                raise ConnectionError(self.run_gone)
            return super().rows(run_id)

    plan, store = queued(root, Silent())
    with pytest.raises(ConnectionError):
        work(plan, store, root, InMemoryTableIO(), events=RunLogSink.for_project(root))
    assert ends(root, "b") == []


def test_the_stamp_of_a_settled_row_is_not_in_the_report(tmp_path: Path) -> None:
    root = write_project(tmp_path, {"a": task_file("a", fail=True), "b": task_file("b", "a")})
    plan, store = queued(root)
    work(plan, store, root, InMemoryTableIO(), events=RunLogSink.for_project(root))
    assert "stamp" in json.loads(row_of(store, "b").result)
    assert "stamp" not in json.dumps(queue_report(plan, store, "run-1").to_dict())
    assert "stamp" not in RunLogSink.for_project(root).path.read_text(encoding="utf-8")


@pytest.mark.parametrize("won", [True, False])
def test_a_task_past_its_budget_is_logged_when_its_end_was_stored(tmp_path: Path, *, won: bool) -> None:
    root = write_project(tmp_path, {"a": task_file("a"), "b": task_file("b", "a")})

    class Fenced(MemoryQueueStore):
        def finish(self, row: QueueRow, *, fence: str, state: str, result: str, now: float) -> None:
            if not won and row.task_id == tid("a"):  # the lease was lost and the other worker ended the task
                stored = row_of(self, "a")
                self._rows["run-1", tid("a")] = replace(stored, token="of-another", state=SUCCEEDED)  # noqa: S106
            super().finish(row, fence=fence, state=state, result=result, now=now)

    plan, store = queued(root, Fenced())
    store.claim(row_of(store, "a"), now=0.0, owner="gone", fence="f1", lease_until=1.0)
    work(
        plan, store, root, InMemoryTableIO(), worker_id="w1", budget=AttemptBudget(task=1),
        events=RunLogSink.for_project(root),
    )  # fmt: skip

    if not won:
        assert ends(root, "a") == []
        return
    (end,) = ends(root, "a")
    assert (end["state"], end["error"]["code"], end["fields"]["settled_by"]) == (FAILED, ATTEMPTS_EXHAUSTED, "w1")
    assert logged(root).tasks[tid("a")].blocks == (tid("b"),)


def test_a_suspect_lost_again_ends_the_lane_of_its_worker_as_given_up(tmp_path: Path) -> None:
    root = write_project(tmp_path, {"a": task_file("a"), "b": task_file("b", "a")})
    plan, store = queued(root)
    lose_as_suspect(store, "a")
    sink = RunLogSink.for_project(root)
    began = {
        "attempt": 1, "environment": "test", "kind": "task_started", "plan_fingerprint": plan.fingerprint,
        "run_id": "run-1", "time": "2026-03-04T08:00:00+00:00", "task_id": tid("a"), "version": 1,
        "fields": {"process": "shed-1"},
    }  # fmt: skip
    sink.path.parent.mkdir(parents=True)
    sink.path.write_text(json.dumps(began) + "\n", encoding="utf-8")

    work(plan, store, root, InMemoryTableIO(), events=sink)

    task = logged(root).tasks[tid("a")]
    assert (task.state, (task.error or {})["code"], task.blocks) == (FAILED, SUSPECT_LOST, (tid("b"),))
    assert [(s.process, s.state) for s in task.stints] == [("shed-1", GIVEN_UP)]
    assert (task.attempts, task.at_least, task.seconds) == (3, True, None)  # two of its claims logged no start


def test_a_task_ended_by_the_time_limit_reads_as_failed(tmp_path: Path) -> None:
    root = write_project(tmp_path, {"a": cooperative("a", pause=5.0), "b": task_file("b", "a")})
    plan, store = queued(root)

    work(
        plan, store, root, InMemoryTableIO(), ceilings=ceilings(floor_seconds=0.1, max_attempts=2),
        cancel=canceller(root), exit_process=exit_raising, events=RunLogSink.for_project(root),
    )  # fmt: skip

    last = ends(root, "a")[-1]
    assert (last["state"], last["error"]["code"], last["seconds"]) == (FAILED, TASK_TIMEOUT, 0.2)
    assert "settled_by" not in last["fields"]
    assert sum(e["error"]["code"] == TASK_TIMEOUT for e in ends(root, "a")) == 1
    task = logged(root).tasks[tid("a")]
    assert ([s.state for s in task.stints], task.attempts, task.at_least) == ([FAILED, FAILED], 2, False)
    assert task.blocks == (tid("b"),)


def test_a_claim_past_the_last_attempt_keeps_the_end_the_last_one_had(tmp_path: Path) -> None:
    """The attempt logged its end and its worker was lost before the store had it: the queue's end is a later one."""
    root = write_project(tmp_path, {"a": task_file("a")})
    plan, store = queued(root)

    class Gone(Exception):  # noqa: N818 - stands for the end of the process
        """The worker's process ended."""

    def gone(*_args: object, **_kwargs: object) -> None:
        raise Gone

    sink, finish = RunLogSink.for_project(root), store.finish
    store.finish = gone  # type: ignore[method-assign, assignment]
    with pytest.raises(Gone):
        work(plan, store, root, InMemoryTableIO(), events=sink, clock=lambda: 0.0, lease_seconds=1.0)
    store.finish = finish  # type: ignore[method-assign]
    (own,) = ends(root, "a")

    work(
        plan, store, root, InMemoryTableIO(), events=sink, ceilings=ceilings(max_attempts=1), exit_process=exit_raising
    )

    assert runs(root) == ["a"]
    task = logged(root).tasks[tid("a")]
    assert (task.state, (task.error or {})["code"]) == (FAILED, TASK_TIMEOUT)
    assert [(s.state, s.finished) for s in task.stints] == [(SUCCEEDED, own["time"])]
    assert task.finished == own["time"]  # the attempt's end, not the moment the queue gave the task up


def test_a_worker_with_no_sink_settles_as_before(tmp_path: Path) -> None:
    root = diamond(tmp_path, fail="a")
    plan, store = queued(root)
    work(plan, store, root, InMemoryTableIO())
    assert {r.state for r in store.rows("run-1")} == {FAILED, BLOCKED}
    assert PENDING not in {r.state for r in store.rows("run-1")}


def test_an_event_that_cannot_be_delivered_is_counted_and_ends_nothing(tmp_path: Path) -> None:
    root = write_project(tmp_path, {"a": task_file("a", fail=True), "b": task_file("b", "a")})
    plan, store = queued(root)
    (tmp_path / "file").write_text("", encoding="utf-8")
    summary = work(plan, store, root, InMemoryTableIO(), events=RunLogSink(tmp_path / "file" / "events.jsonl"))
    assert row_of(store, "b").state == BLOCKED
    assert summary.sink_failures == 3  # the start and the end of a, and the end of b
