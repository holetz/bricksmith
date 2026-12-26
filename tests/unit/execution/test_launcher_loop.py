"""The launcher loop over a frozen queue: it starts, stops and logs through a worker pool until the run ends."""

from __future__ import annotations

import logging
import textwrap
import threading
from typing import TYPE_CHECKING

import pytest

from bricksmith.context import ExecutionContext
from bricksmith.errors import ValidationError
from bricksmith.graph import load_graph
from bricksmith.ops.events import ListSink, RunEvents
from bricksmith.plan import Plan, PlanEntry, Selection, build_plan
from bricksmith.runner import InMemoryTableIO
from bricksmith.runner.launcher import (
    ClassPolicy,
    LauncherSettings,
    PoolWorker,
    ThreadWorkerPool,
    WorkerStoppedError,
    run_launcher,
    stoppable_wait,
)
from bricksmith.runner.loader import load_task_class
from bricksmith.runner.queue import SUCCEEDED, MemoryQueueStore, freeze_plan, run_worker

if TYPE_CHECKING:
    from pathlib import Path

CTX = ExecutionContext(environment="test", parameters={})
SETTINGS = LauncherSettings(10.0, {"default": ClassPolicy(startup_seconds=30.0, rate_per_hour=1.0)})


def entry(task_id: str, *depends_on: str) -> PlanEntry:
    return PlanEntry(task_id, "run", "selected", "root", "task", "x.py", "X", depends_on=depends_on)


class FakePool:
    """Workers that exist only as ids; the test plays their claims on the store."""

    def __init__(self, clock: list[float]) -> None:
        self.clock = clock
        self.running: dict[str, PoolWorker] = {}
        self.started: list[str] = []
        self.stopped: list[str] = []

    def workers(self) -> list[PoolWorker]:
        return list(self.running.values())

    def start(self, worker_class: str) -> str:
        worker_id = f"w{len(self.started) + 1}"
        self.running[worker_id] = PoolWorker(worker_id, worker_class, self.clock[0])
        self.started.append(worker_id)
        return worker_id

    def stop(self, worker_id: str) -> None:
        self.running.pop(worker_id, None)
        self.stopped.append(worker_id)


@pytest.mark.parametrize("form", ["a sink", "a RunEvents"])
def test_the_loop_starts_for_ready_work_logs_each_cycle_and_ends_when_terminal(
    caplog: pytest.LogCaptureFixture, form: str
) -> None:
    plan = Plan(Selection(), "g", (entry("a"), entry("b", "a")))
    store = MemoryQueueStore()
    freeze_plan(plan, store, "run-1")
    clock = [1000.0]
    pool = FakePool(clock)
    sink = ListSink()
    events = sink if form == "a sink" else RunEvents(sink, plan.fingerprint, run_id="run-1")
    script = iter(["claim a", "finish a", "claim b", "finish b"])

    def step(_seconds: float) -> None:
        clock[0] += 10.0
        action, task_id = next(script).split()
        row = next(r for r in store.rows("run-1") if r.task_id == task_id)
        if action == "claim":
            store.claim(row, now=clock[0], owner="w1", fence=f"f-{task_id}", lease_until=clock[0] + 300)
        else:
            store.finish(row, fence=f"f-{task_id}", state=SUCCEEDED, result="{}", now=clock[0])

    with caplog.at_level(logging.INFO, logger="bricksmith.runner.launcher"):
        report = run_launcher(
            plan, store, pool, run_id="run-1", settings=SETTINGS, durations={"a": 100.0, "b": 100.0},
            poll_seconds=0, clock=lambda: clock[0], wait=step, events=events,
        )  # fmt: skip

    assert pool.started == ["w1"]
    assert report.started == ("w1",)
    assert report.stopped == ("w1",)
    assert report.cycles == 4
    assert [e.kind for e in sink.events] == ["launcher_cycle"] * 4
    assert [e.fields["cycle"] for e in sink.events] == [1, 2, 3, 4]
    assert {(e.run_id, e.plan_fingerprint) for e in sink.events} == {("run-1", plan.fingerprint)}
    assert sink.events[0].fields["starts"][0]["reason"].startswith("backlog")
    assert any("cycle 1: start 1" in r.getMessage() for r in caplog.records)
    assert any("every task is terminal" in r.getMessage() for r in caplog.records)


def test_an_idle_worker_with_nothing_imminent_is_stopped() -> None:
    plan = Plan(Selection(), "g", (entry("a"), entry("b", "a"), entry("c")))
    store = MemoryQueueStore()
    freeze_plan(plan, store, "run-1")
    clock = [0.0]
    pool = FakePool(clock)
    pool.running = {"w1": PoolWorker("w1", "default", 0.0), "w9": PoolWorker("w9", "default", 0.0)}
    rows = {r.task_id: r for r in store.rows("run-1")}
    store.claim(rows["a"], now=0.0, owner="w1", fence="fa", lease_until=999.0)
    store.claim(rows["c"], now=0.0, owner="w9", fence="fc", lease_until=999.0)
    calls = [0]

    def step(_seconds: float) -> None:
        calls[0] += 1
        clock[0] += 40.0
        current = {r.task_id: r for r in store.rows("run-1")}
        if calls[0] == 1:  # c ends; a still has 960s to go, so b is not imminent
            store.finish(current["c"], fence="fc", state=SUCCEEDED, result="{}", now=clock[0])
        elif calls[0] == 2:
            store.finish(current["a"], fence="fa", state=SUCCEEDED, result="{}", now=clock[0])
            store.claim(current["b"], now=clock[0], owner="w1", fence="fb", lease_until=999.0)
        else:
            store.finish(current["b"], fence="fb", state=SUCCEEDED, result="{}", now=clock[0])

    report = run_launcher(
        plan, store, pool, run_id="run-1", settings=SETTINGS, durations={"a": 1000.0, "b": 50.0, "c": 20.0},
        poll_seconds=0, clock=lambda: clock[0], wait=step,
    )  # fmt: skip
    assert pool.stopped[0] == "w9"
    assert report.stopped == ("w9", "w1")
    assert pool.started == []


def test_an_unfrozen_queue_is_refused() -> None:
    plan = Plan(Selection(), "g", (entry("a"),))
    with pytest.raises(ValidationError, match="freeze the plan"):
        run_launcher(plan, MemoryQueueStore(), FakePool([0.0]), run_id="none", settings=SETTINGS, durations={})


def test_events_made_for_another_run_are_refused_before_a_worker_starts() -> None:
    plan = Plan(Selection(), "g", (entry("a"),))
    store = MemoryQueueStore()
    freeze_plan(plan, store, "run-1")
    pool = FakePool([0.0])

    def cycled(_seconds: float) -> None:
        pytest.fail("the launcher ran a cycle")

    with pytest.raises(ValidationError, match=r"'run-2' is not this run's 'run-1'"):
        run_launcher(
            plan, store, pool, run_id="run-1", settings=SETTINGS, durations={},
            events=RunEvents(ListSink(), plan.fingerprint, run_id="run-2"), wait=cycled,
        )  # fmt: skip
    assert pool.started == []


def test_stoppable_wait_ends_a_worker_only_once_stopped() -> None:
    stopped = threading.Event()
    wait = stoppable_wait(stopped)
    wait(0)
    stopped.set()
    with pytest.raises(WorkerStoppedError):
        wait(0)


def project(root: Path, names: tuple[str, ...]) -> Path:
    for name in names:
        path = root / "catalogs" / "main" / "flow" / f"{name}.py"
        path.parent.mkdir(parents=True, exist_ok=True)
        body = f"""
            from bricksmith.tasks import Task

            class {name.title()}(Task):
                outputs = '{name}_t'

                def run(self, ctx):
                    ctx.write('{name}_t', 1)
            """
        path.write_text(textwrap.dedent(body), encoding="utf-8")
    return root


def test_a_thread_pool_of_queue_workers_finishes_the_run(tmp_path: Path) -> None:
    root = project(tmp_path, ("a", "b", "c"))
    plan = build_plan(load_graph(root, context=CTX))
    store = MemoryQueueStore()
    freeze_plan(plan, store, "run-1")
    io = InMemoryTableIO()

    def work(worker_id: str, stopped: threading.Event) -> object:
        return run_worker(
            plan, store, run_id="run-1", project_root=root, execution=CTX, table_io=io, worker_id=worker_id,
            poll_seconds=0.01, wait=stoppable_wait(stopped), loader=load_task_class, revision="test",
        )  # fmt: skip

    pool = ThreadWorkerPool(work)
    settings = LauncherSettings(10.0, {"default": ClassPolicy(startup_seconds=0.0, rate_per_hour=1.0, max_workers=2)})
    durations = {e.task_id: 100.0 for e in plan.entries}
    report = run_launcher(plan, store, pool, run_id="run-1", settings=settings, durations=durations, poll_seconds=0.01)
    pool.join(10)

    assert pool.errors == []
    assert {r.state for r in store.rows("run-1")} == {SUCCEEDED}
    assert 1 <= len(report.started) <= 2
    assert pool.workers() == []
