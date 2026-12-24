"""A queue worker stamps its first claim and records its startup phases in the run log (synthetic)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from bricksmith.ops.events import WORKER_STARTED, ListSink, RunEvents
from bricksmith.runner import InMemoryTableIO
from bricksmith.runner.queue import MemoryQueueStore, freeze_plan
from bricksmith.runner.startup import WorkerStartup
from tests.unit.execution.test_task_queue import diamond, plan_of, work

if TYPE_CHECKING:
    from pathlib import Path


class Ticks:
    """A clock that moves one second per reading, from 200."""

    def __init__(self) -> None:
        self.now = 199.0

    def __call__(self) -> float:
        self.now += 1.0
        return self.now


def queued(tmp_path: Path) -> tuple[MemoryQueueStore, Path]:
    root = diamond(tmp_path)
    store = MemoryQueueStore()
    freeze_plan(plan_of(root), store, "run-1")
    return store, root


def given() -> WorkerStartup:
    return WorkerStartup("ignored", submitted=100.0, compute_ready=130.0, environment_installed=190.0)


def test_the_worker_record_holds_the_four_times_and_the_event_carries_them(tmp_path: Path) -> None:
    store, root = queued(tmp_path)
    sink = ListSink()
    plan = plan_of(root)
    events = RunEvents(sink, plan.fingerprint, run_id="run-1")
    summary = work(
        plan, store, root, InMemoryTableIO(), startup=given(), worker_id="w1", worker_class=None,
        events=events, clock=Ticks(),
    )  # fmt: skip
    record = summary.startup
    assert record is not None
    assert (record.worker_id, record.submitted, record.compute_ready, record.environment_installed) == (
        "w1", 100.0, 130.0, 190.0,
    )  # fmt: skip
    assert record.first_claim is not None
    assert record.phases()["installed_to_claim"] == record.first_claim - 190.0
    started = [e for e in sink.events if e.kind == WORKER_STARTED]
    assert len(started) == 1
    assert WorkerStartup.from_dict(started[0].fields) == record
    assert started[0].run_id == "run-1"


def test_the_record_takes_the_workers_class(tmp_path: Path) -> None:
    store, root = queued(tmp_path)
    summary = work(plan_of(root), store, root, InMemoryTableIO(), startup=given(), worker_class="default")
    assert summary.startup is not None
    assert summary.startup.worker_class == "default"


def test_a_worker_that_claims_nothing_emits_nothing(tmp_path: Path) -> None:
    store, root = queued(tmp_path)
    work(plan_of(root), store, root, InMemoryTableIO())  # a first worker runs the whole queue
    sink = ListSink()
    plan = plan_of(root)
    events = RunEvents(sink, plan.fingerprint, run_id="run-1")
    summary = work(plan, store, root, InMemoryTableIO(), startup=given(), events=events)
    assert summary.startup is None
    assert sink.events == []


def test_a_worker_without_startup_behaves_as_before(tmp_path: Path) -> None:
    store, root = queued(tmp_path)
    sink = ListSink()
    plan = plan_of(root)
    summary = work(plan, store, root, InMemoryTableIO(), events=RunEvents(sink, plan.fingerprint, run_id="run-1"))
    assert summary.startup is None
    assert len(summary.ran) == 4
    assert all(e.kind != WORKER_STARTED for e in sink.events)
