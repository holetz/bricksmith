"""Attempt budgets: a task claimed past its budget fails without running; a run at its budget stops claiming."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest

from bricksmith.errors import ValidationError
from bricksmith.runner import InMemoryTableIO
from bricksmith.runner.queue import (
    ATTEMPTS_EXHAUSTED,
    BLOCKED,
    FAILED,
    PENDING,
    SUCCEEDED,
    AttemptBudget,
    MemoryQueueStore,
    freeze_plan,
)
from tests.unit.execution.test_task_queue import diamond, plan_of, runs, task_file, tid, work, write_project

if TYPE_CHECKING:
    from pathlib import Path


def test_a_claim_beyond_the_task_budget_fails_without_running(tmp_path: Path) -> None:
    root = write_project(tmp_path, {"a": task_file("a"), "b": task_file("b", "a")})
    plan = plan_of(root)
    store = MemoryQueueStore()
    first = freeze_plan(plan, store, "run-1")[0]
    store.claim(first, now=0.0, owner="gone-1", fence="f1", lease_until=1.0)

    summary = work(plan, store, root, InMemoryTableIO(), budget=AttemptBudget(task=1))

    assert runs(root) == []
    stored = {r.task_id: r for r in store.rows("run-1")}
    assert stored[tid("a")].state == FAILED
    error = json.loads(stored[tid("a")].result)["error"]
    assert error["code"] == ATTEMPTS_EXHAUSTED
    assert stored[tid("b")].state == BLOCKED
    assert tid("a") in summary.ran
    assert not summary.exhausted


def test_a_task_within_its_budget_runs(tmp_path: Path) -> None:
    root = write_project(tmp_path, {"a": task_file("a")})
    plan = plan_of(root)
    store = MemoryQueueStore()
    freeze_plan(plan, store, "run-1")

    work(plan, store, root, InMemoryTableIO(), budget=AttemptBudget(task=1, queue=5))

    assert runs(root) == ["a"]
    assert store.rows("run-1")[0].state == SUCCEEDED


def test_a_run_at_its_queue_budget_stops_claiming(tmp_path: Path) -> None:
    root = diamond(tmp_path)
    plan = plan_of(root)
    store = MemoryQueueStore()
    freeze_plan(plan, store, "run-1")

    summary = work(plan, store, root, InMemoryTableIO(), budget=AttemptBudget(queue=2))

    assert summary.exhausted
    assert len(runs(root)) == 2
    assert sum(r.claims for r in store.rows("run-1")) == 2
    assert [r.state for r in store.rows("run-1")].count(PENDING) == 2


def test_without_a_budget_nothing_is_bounded(tmp_path: Path) -> None:
    root = diamond(tmp_path)
    plan = plan_of(root)
    store = MemoryQueueStore()
    freeze_plan(plan, store, "run-1")

    summary = work(plan, store, root, InMemoryTableIO())

    assert not summary.exhausted
    assert {r.state for r in store.rows("run-1")} == {SUCCEEDED}


@pytest.mark.parametrize("budget", [{"task": 0}, {"queue": 0}, {"task": -1}])
def test_a_budget_below_one_is_refused(budget: dict[str, int]) -> None:
    with pytest.raises(ValidationError, match="attempt budget"):
        AttemptBudget(**budget)
