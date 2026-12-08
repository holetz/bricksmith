"""A queue records the code revision it opened with; a worker on another revision follows the declared policy."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

import pytest

from bricksmith.errors import PlanError, ValidationError
from bricksmith.runner import InMemoryTableIO
from bricksmith.runner.queue import PENDING, SUCCEEDED, MemoryQueueStore, freeze_plan
from bricksmith.runner.queue_marks import mark_excluded
from bricksmith.runner.queue_revision import (
    ADOPT_IF_COMPATIBLE,
    ADOPTED,
    LEGACY,
    REFUSED,
    SAME,
    RevisionPolicy,
    decide,
)
from bricksmith.storage.provenance import UNKNOWN
from tests.unit.execution.test_task_queue import diamond, plan_of, runs, task_file, tid, work, write_project

if TYPE_CHECKING:
    from pathlib import Path

ADOPT = RevisionPolicy(ADOPT_IF_COMPATIBLE)


# --- recording the opening revision ------------------------------------------------------------------------------


def test_freeze_stamps_the_opening_revision_on_every_row(tmp_path: Path) -> None:
    plan = plan_of(diamond(tmp_path))

    rows = freeze_plan(plan, MemoryQueueStore(), "run-1", revision="v1")

    assert {r.revision for r in rows} == {"v1"}


def test_a_restart_keeps_the_revision_the_queue_opened_with(tmp_path: Path) -> None:
    plan = plan_of(diamond(tmp_path))
    store = MemoryQueueStore()
    freeze_plan(plan, store, "run-1", revision="v1")

    rows = freeze_plan(plan, store, "run-1", revision="v2")

    assert {r.revision for r in rows} == {"v1"}


def test_a_queue_frozen_without_a_revision_leaves_it_unrecorded(tmp_path: Path) -> None:
    rows = freeze_plan(plan_of(diamond(tmp_path)), MemoryQueueStore(), "run-1")

    assert {r.revision for r in rows} == {""}


# --- the policy ----------------------------------------------------------------------------------------------------


def opened_at_v1(tmp_path: Path) -> tuple[MemoryQueueStore, Path]:
    """A queue of ``a -> b`` opened at revision ``v1`` from the project in ``tmp_path/v1``."""
    root = write_project(tmp_path / "v1", {"a": task_file("a"), "b": task_file("b", "a")})
    store = MemoryQueueStore()
    freeze_plan(plan_of(root), store, "run-1", revision="v1")
    return store, root


def test_under_refuse_a_worker_on_another_revision_exits_without_claiming(tmp_path: Path) -> None:
    store, root = opened_at_v1(tmp_path)

    summary = work(plan_of(root), store, root, InMemoryTableIO(), revision="v2")

    assert runs(root) == []
    assert {(r.state, r.claims) for r in store.rows("run-1")} == {(PENDING, 0)}
    assert summary.ran == ()
    assert summary.revision is not None
    assert (summary.revision.opened, summary.revision.running) == ("v1", "v2")
    assert (summary.revision.policy, summary.revision.action) == ("refuse", REFUSED)


def test_under_adopt_an_added_unrelated_task_is_adopted_and_the_new_code_runs_the_frozen_rows(tmp_path: Path) -> None:
    store, root = opened_at_v1(tmp_path)
    new = write_project(tmp_path / "v2", {"a": task_file("a"), "b": task_file("b", "a"), "c": task_file("c")})

    summary = work(plan_of(new), store, new, InMemoryTableIO(), revision="v2", revision_policy=ADOPT)

    assert summary.revision is not None
    assert summary.revision.action == ADOPTED
    assert runs(root) == []
    assert runs(new) == ["a", "b"]
    assert {r.task_id: r.state for r in store.rows("run-1")} == {tid("a"): SUCCEEDED, tid("b"): SUCCEEDED}


def test_under_adopt_a_changed_edge_is_refused(tmp_path: Path) -> None:
    store, _ = opened_at_v1(tmp_path)
    new = write_project(tmp_path / "v2", {"a": task_file("a"), "b": task_file("b")})

    summary = work(plan_of(new), store, new, InMemoryTableIO(), revision="v2", revision_policy=ADOPT)

    assert runs(new) == []
    assert summary.revision is not None
    assert summary.revision.action == REFUSED
    assert tid("b") in summary.revision.reason
    assert {r.claims for r in store.rows("run-1")} == {0}


def test_under_adopt_an_edge_to_an_added_task_is_refused(tmp_path: Path) -> None:
    store, _ = opened_at_v1(tmp_path)
    new = write_project(tmp_path / "v2", {"a": task_file("a", "c"), "b": task_file("b", "a"), "c": task_file("c")})

    summary = work(plan_of(new), store, new, InMemoryTableIO(), revision="v2", revision_policy=ADOPT)

    assert summary.revision is not None
    assert summary.revision.action == REFUSED
    assert tid("a") in summary.revision.reason
    assert runs(new) == []


def test_under_adopt_a_removed_task_is_refused(tmp_path: Path) -> None:
    store, _ = opened_at_v1(tmp_path)
    new = write_project(tmp_path / "v2", {"a": task_file("a")})

    summary = work(plan_of(new), store, new, InMemoryTableIO(), revision="v2", revision_policy=ADOPT)

    assert summary.revision is not None
    assert summary.revision.action == REFUSED
    assert "no longer in the plan" in summary.revision.reason


def test_a_worker_on_the_opening_revision_runs_as_before(tmp_path: Path) -> None:
    store, root = opened_at_v1(tmp_path)

    summary = work(plan_of(root), store, root, InMemoryTableIO(), revision="v1")

    assert summary.revision is not None
    assert summary.revision.action == SAME
    assert runs(root) == ["a", "b"]


def test_the_opening_revision_with_another_plan_is_still_refused(tmp_path: Path) -> None:
    store, _ = opened_at_v1(tmp_path)
    new = write_project(tmp_path / "v2", {"a": task_file("a"), "b": task_file("b", "a"), "c": task_file("c")})

    with pytest.raises(PlanError, match="another plan"):
        work(plan_of(new), store, new, InMemoryTableIO(), revision="v1", revision_policy=ADOPT)


def test_a_queue_with_no_recorded_revision_applies_no_policy(tmp_path: Path) -> None:
    root = diamond(tmp_path)
    plan = plan_of(root)
    store = MemoryQueueStore()
    freeze_plan(plan, store, "run-1")

    summary = work(plan, store, root, InMemoryTableIO(), revision="v2")

    assert summary.revision is not None
    assert summary.revision.action == LEGACY
    assert {r.state for r in store.rows("run-1")} == {SUCCEEDED}


def test_each_worker_logs_its_decision_once(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    store, root = opened_at_v1(tmp_path)

    with caplog.at_level(logging.INFO, logger="bricksmith.runner.queue"):
        work(plan_of(root), store, root, InMemoryTableIO(), revision="v2", worker_id="w-2")

    [record] = [r for r in caplog.records if r.name == "bricksmith.runner.queue"]
    assert record.levelno == logging.WARNING
    assert record.getMessage() == (
        "worker w-2: queue opened at v1, worker runs v2, policy refuse: refused (the policy refuses another revision)"
    )


def test_under_adopt_an_operator_excluded_task_does_not_refuse_the_queue(tmp_path: Path) -> None:
    store, root = opened_at_v1(tmp_path)
    plan = plan_of(root)
    mark_excluded(plan, store, "run-1", tid("a"), reason="not this run", apply=True)

    setup = decide(store.rows("run-1"), plan, root, running="v2", worker="w", policy=ADOPT)

    assert setup.decision.action == ADOPTED
    assert setup.decision.reason == ""


@pytest.mark.parametrize("running", ["abc+dirty", UNKNOWN])
def test_a_dirty_or_unknown_worker_revision_is_another_revision(tmp_path: Path, running: str) -> None:
    plan = plan_of(diamond(tmp_path))
    rows = freeze_plan(plan, MemoryQueueStore(), "run-1", revision=running)

    setup = decide(rows, plan, tmp_path, running=running, worker="w")

    assert setup.decision.action == REFUSED


def test_an_unknown_policy_is_refused() -> None:
    with pytest.raises(ValidationError, match="unknown revision policy"):
        RevisionPolicy("sometimes")
