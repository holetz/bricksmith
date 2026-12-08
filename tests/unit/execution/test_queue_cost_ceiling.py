"""The queue worker's cost ceiling: once the measured cost passes it nothing more is claimed (synthetic)."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from bricksmith.errors import ValidationError
from bricksmith.runner import InMemoryTableIO
from bricksmith.runner.queue import PENDING, SUCCEEDED, MemoryQueueStore, freeze_plan
from tests.unit.execution.test_run_cost_ceiling import Inbox, Meter
from tests.unit.execution.test_task_queue import diamond, plan_of, runs, work

if TYPE_CHECKING:
    from pathlib import Path


def queued(tmp_path: Path) -> tuple[MemoryQueueStore, Path]:
    root = diamond(tmp_path)
    store = MemoryQueueStore()
    freeze_plan(plan_of(root), store, "run-1")
    return store, root


def test_a_worker_claims_nothing_more_once_the_measured_cost_passes_the_ceiling(tmp_path: Path) -> None:
    store, root = queued(tmp_path)
    inbox = Inbox()
    summary = work(
        plan_of(root), store, root, InMemoryTableIO(), cost_ceiling=15, measured_cost=Meter(10), notifier=inbox
    )
    assert summary.stopped == "cost ceiling of 15 reached"
    assert len(summary.ran) == 1
    assert len(runs(root)) == 1
    states = [r.state for r in store.rows("run-1")]
    assert states.count(SUCCEEDED) == 1
    assert states.count(PENDING) == 3
    assert [(a.kind, a.severity) for a in inbox.alerts] == [("run_cost_ceiling", "critical")]
    assert inbox.alerts[0].details == {"measured": 20.0, "ceiling": 15.0}


def test_a_worker_within_its_cost_ceiling_runs_every_task(tmp_path: Path) -> None:
    store, root = queued(tmp_path)
    inbox = Inbox()
    summary = work(
        plan_of(root), store, root, InMemoryTableIO(), cost_ceiling=1000, measured_cost=Meter(1), notifier=inbox
    )
    assert summary.stopped == ""
    assert len(summary.ran) == 4
    assert inbox.alerts == []


def test_the_ceiling_stops_a_worker_without_a_notifier(tmp_path: Path) -> None:
    store, root = queued(tmp_path)
    summary = work(plan_of(root), store, root, InMemoryTableIO(), cost_ceiling=5, measured_cost=Meter(10))
    assert summary.stopped == "cost ceiling of 5 reached"
    assert summary.ran == ()


def test_a_restart_without_the_ceiling_finishes_the_stopped_run(tmp_path: Path) -> None:
    store, root = queued(tmp_path)
    io = InMemoryTableIO()
    work(plan_of(root), store, root, io, cost_ceiling=15, measured_cost=Meter(10))
    summary = work(plan_of(root), store, root, io)
    assert summary.stopped == ""
    assert {r.state for r in store.rows("run-1")} == {SUCCEEDED}
    assert len(runs(root)) == 4


@pytest.mark.parametrize("ceiling", [0, -1.0])
def test_a_worker_cost_ceiling_must_be_positive(tmp_path: Path, ceiling: float) -> None:
    store, root = queued(tmp_path)
    with pytest.raises(ValidationError, match="cost_ceiling must be positive"):
        work(plan_of(root), store, root, InMemoryTableIO(), cost_ceiling=ceiling, measured_cost=Meter(1))


def test_a_worker_cost_ceiling_needs_a_measure_and_claims_nothing(tmp_path: Path) -> None:
    store, root = queued(tmp_path)
    with pytest.raises(ValidationError, match="needs measured_cost"):
        work(plan_of(root), store, root, InMemoryTableIO(), cost_ceiling=10)
    assert {r.state for r in store.rows("run-1")} == {PENDING}
