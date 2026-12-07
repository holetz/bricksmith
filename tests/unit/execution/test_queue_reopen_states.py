"""Reopen every failed and blocked task of a run: a preview by default, pending again with ``apply``."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from bricksmith.runner import InMemoryTableIO
from bricksmith.runner.queue import BLOCKED, FAILED, PENDING, SUCCEEDED, SUSPECT, MemoryQueueStore, freeze_plan
from bricksmith.runner.queue_marks import QueueMarkError, reopen, reopen_states
from tests.unit.execution.test_task_queue import plan_of, runs, task_file, tid, work, write_project

if TYPE_CHECKING:
    from pathlib import Path

    from bricksmith.plan import Plan


BREAK = "Path(__file__).parents[3].joinpath('break')"


def breakable(name: str, *reads: str) -> str:
    """A task that fails while a ``break`` file sits in the project, else writes its table."""
    lines = task_file(name, *reads).splitlines()
    at = lines.index("    def run(self, ctx):") + 1
    lines[at:at] = [f"        if {BREAK}.exists():", f"            raise RuntimeError('{name} broke')"]
    return "\n".join(lines) + "\n"


def failed_run(tmp_path: Path) -> tuple[Path, Plan, MemoryQueueStore, InMemoryTableIO]:
    """Diamond a -> (b, c) -> d where c fails: d is blocked, a and b succeed."""
    root = write_project(tmp_path, {
        "a": task_file("a"), "b": task_file("b", "a"), "c": breakable("c", "a"), "d": task_file("d", "b", "c"),
    })  # fmt: skip
    (root / "break").write_text("", encoding="utf-8")
    plan = plan_of(root)
    store = MemoryQueueStore()
    io = InMemoryTableIO()
    freeze_plan(plan, store, "run-1")
    work(plan, store, root, io)
    return root, plan, store, io


def states(store: MemoryQueueStore) -> dict[str, str]:
    return {r.task_id: r.state for r in store.rows("run-1")}


def test_reopen_states_previews_by_default(tmp_path: Path) -> None:
    _, _, store, _ = failed_run(tmp_path)
    before = states(store)

    mark = reopen_states(store, "run-1")

    assert not mark.applied
    assert [(c.task_id, c.before, c.after) for c in mark.changes] == [
        (tid("d"), BLOCKED, PENDING),
        (tid("c"), FAILED, PENDING),
    ]
    assert states(store) == before


def test_reopen_states_returns_failed_and_blocked_to_pending_and_the_run_finishes(tmp_path: Path) -> None:
    root, plan, store, io = failed_run(tmp_path)
    (root / "break").unlink()

    reopen_states(store, "run-1", apply=True)
    reopened = {r.task_id: r for r in store.rows("run-1")}
    assert (reopened[tid("c")].claims, reopened[tid("c")].result, reopened[tid("c")].reclaims) == (0, "", 0)
    work(plan, store, root, io)

    assert set(states(store).values()) == {SUCCEEDED}
    assert runs(root).count("a") == 1
    assert runs(root).count("b") == 1


def test_reopen_states_can_take_only_one_state(tmp_path: Path) -> None:
    _, _, store, _ = failed_run(tmp_path)

    blocked_only = reopen_states(store, "run-1", failed=False, apply=True)

    assert [c.task_id for c in blocked_only.changes] == [tid("d")]
    assert states(store)[tid("c")] == FAILED


def test_reopen_states_refuses_without_a_state_or_a_run(tmp_path: Path) -> None:
    _, _, store, _ = failed_run(tmp_path)

    with pytest.raises(QueueMarkError, match="failed, blocked"):
        reopen_states(store, "run-1", failed=False, blocked=False)
    with pytest.raises(QueueMarkError, match="not queued"):
        reopen_states(store, "run-2")


def test_reopen_clears_a_suspect(tmp_path: Path) -> None:
    root = write_project(tmp_path, {"a": task_file("a")})
    plan = plan_of(root)
    store = MemoryQueueStore()
    row = freeze_plan(plan, store, "run-1")[0]
    store.mark(row, changes={"state": FAILED, "suspect": True, "reclaims": 2, "claims": 3}, now=5.0)

    reopen(plan, store, "run-1", tid("a"), apply=True)

    stored = store.rows("run-1")[0]
    assert (stored.state, stored.suspect, stored.reclaims, stored.claims) == (PENDING, False, 0, 0)
    assert stored.state != SUSPECT
