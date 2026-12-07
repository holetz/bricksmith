"""Operator marks on an open queue: done outside with a history proof, out of this run, and subtree reopen."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.runner import InMemoryTableIO
from bricksmith.runner.queue import (
    BLOCKED,
    EXCLUDED,
    FAILED,
    OUTSIDE,
    PENDING,
    QUEUE,
    SKIPPED,
    SUCCEEDED,
    MemoryQueueStore,
    QueueRow,
    freeze_plan,
    queue_report,
)
from bricksmith.runner.queue_marks import (
    HistoryCommit,
    QueueMarkError,
    StatementHistory,
    mark_excluded,
    mark_outside,
    reopen,
)
from tests.unit.execution.test_task_queue import diamond, plan_of, runs, tid, work

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

    from bricksmith.plan import Plan

OPENED = 1_000.0


@dataclass
class History:
    """A table history double: commits per table, and the tables asked for."""

    commits_by_table: dict[str, list[HistoryCommit]] = field(default_factory=dict)
    asked: list[str] = field(default_factory=list)

    def commits(self, table: str) -> list[HistoryCommit]:
        self.asked.append(table)
        return self.commits_by_table.get(table, [])


class Clock:
    def __init__(self, start: float = 2_000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        self.now += 1.0
        return self.now


def table_of(plan: Plan, name: str) -> str:
    entry = next(e for e in plan.entries if e.task_id == tid(name))
    return entry.targets[0].physical


def wrote(plan: Plan, name: str, *, epoch: float = OPENED + 50, operation: str = "WRITE") -> History:
    return History({table_of(plan, name): [HistoryCommit(3, OPENED - 10, "WRITE"), HistoryCommit(7, epoch, operation)]})


def states(store: MemoryQueueStore) -> dict[str, tuple[str, str]]:
    return {r.task_id.rsplit(".", 1)[1]: (r.state, r.origin) for r in store.rows("run-1")}


def failed_run(root: Path, fail: str = "b") -> tuple[Plan, MemoryQueueStore, InMemoryTableIO]:
    plan = plan_of(diamond(root, fail=fail))
    store = MemoryQueueStore()
    freeze_plan(plan, store, "run-1", now=OPENED)
    io = InMemoryTableIO()
    work(plan, store, root, io)
    assert states(store)["b"] == (FAILED, QUEUE)
    assert states(store)["d"] == (BLOCKED, QUEUE)
    return plan, store, io


# --- done outside ------------------------------------------------------------------------------------------------


def test_a_failed_task_marked_outside_finishes_by_adoption_without_running_again(tmp_path: Path) -> None:
    plan, store, io = failed_run(tmp_path)
    io.tables[table_of(plan, "b")] = 1  # the write done outside the queue

    mark = mark_outside(
        plan, store, "run-1", tid("b"), reason="rerun on a larger cluster", history=wrote(plan, "b"), apply=True
    )
    work(plan, store, tmp_path, io)

    assert mark.applied
    assert [(c.task_id, c.before, c.after) for c in mark.changes] == [
        (tid("b"), FAILED, SUCCEEDED),
        (tid("d"), BLOCKED, PENDING),
    ]
    assert runs(tmp_path).count("b") == 1
    assert runs(tmp_path).count("d") == 1
    report = queue_report(plan, store, "run-1")
    assert report.ok
    by_id = {r.task_id: r for r in report.results}
    assert (by_id[tid("b")].state, by_id[tid("b")].origin) == (SUCCEEDED, OUTSIDE)
    assert "rerun on a larger cluster" in by_id[tid("b")].reason
    assert "version 7" in by_id[tid("b")].reason
    assert by_id[tid("b")].writes == ((table_of(plan, "b"), "WRITE"),)
    assert by_id[tid("d")].origin == ""


def test_a_mark_is_a_preview_unless_applied(tmp_path: Path) -> None:
    plan, store, _ = failed_run(tmp_path)
    before = store.rows("run-1")

    mark = mark_outside(plan, store, "run-1", tid("b"), reason="done by hand", history=wrote(plan, "b"))

    assert not mark.applied
    assert [c.task_id for c in mark.changes] == [tid("b"), tid("d")]
    assert [p.version for p in mark.proofs] == [7]
    assert mark.lines()[-1].startswith("preview only")
    assert json.loads(json.dumps(mark.to_dict()))["proofs"][0]["table"] == table_of(plan, "b")
    assert store.rows("run-1") == before


@pytest.mark.parametrize(
    ("epoch", "operation"),
    [(OPENED - 1, "WRITE"), (OPENED + 50, "OPTIMIZE"), (OPENED + 50, "SET TBLPROPERTIES")],
)
def test_a_mark_without_a_write_after_opening_is_refused(tmp_path: Path, epoch: float, operation: str) -> None:
    plan, store, _ = failed_run(tmp_path)
    before = store.rows("run-1")
    history = wrote(plan, "b", epoch=epoch, operation=operation)

    with pytest.raises(QueueMarkError, match="no write in its history after the queue opened"):
        mark_outside(plan, store, "run-1", tid("b"), reason="done by hand", history=history, apply=True)
    assert store.rows("run-1") == before


def test_a_history_that_cannot_be_read_refuses_the_mark(tmp_path: Path) -> None:
    plan, store, _ = failed_run(tmp_path)

    class Broken:
        def commits(self, table: str) -> list[HistoryCommit]:
            msg = f"{table} is not a Delta table"
            raise RuntimeError(msg)

    with pytest.raises(QueueMarkError, match="cannot read the history"):
        mark_outside(plan, store, "run-1", tid("b"), reason="done", history=Broken(), apply=True)


def test_a_mark_needs_a_reason(tmp_path: Path) -> None:
    plan, store, _ = failed_run(tmp_path)

    with pytest.raises(QueueMarkError, match="needs a reason"):
        mark_outside(plan, store, "run-1", tid("b"), reason=" ", history=wrote(plan, "b"), apply=True)
    with pytest.raises(QueueMarkError, match="needs a reason"):
        mark_excluded(plan, store, "run-1", tid("b"), reason="", apply=True)


def test_a_claimed_or_succeeded_task_cannot_be_marked(tmp_path: Path) -> None:
    plan = plan_of(diamond(tmp_path))
    store = MemoryQueueStore()
    rows = freeze_plan(plan, store, "run-1", now=OPENED)
    store.claim(rows[0], now=1.0, owner="w1", fence="t1", lease_until=9.0)
    store.finish(rows[0], fence="t1", state=SUCCEEDED, result="", now=2.0)
    store.claim(rows[1], now=3.0, owner="w2", fence="t2", lease_until=OPENED * 9)

    with pytest.raises(QueueMarkError, match="claimed by w2"):
        mark_outside(plan, store, "run-1", rows[1].task_id, reason="done", history=History(), apply=True)
    with pytest.raises(QueueMarkError, match="is succeeded"):
        mark_excluded(plan, store, "run-1", rows[0].task_id, reason="not needed", apply=True)


def test_a_queue_that_does_not_record_its_opening_needs_since(tmp_path: Path) -> None:
    plan = plan_of(diamond(tmp_path))
    store = MemoryQueueStore()
    freeze_plan(plan, store, "run-1", now=0.0)

    with pytest.raises(QueueMarkError, match="since="):
        mark_outside(plan, store, "run-1", tid("a"), reason="done", history=wrote(plan, "a"))
    mark = mark_outside(plan, store, "run-1", tid("a"), reason="done", history=wrote(plan, "a"), since=OPENED)
    assert [p.version for p in mark.proofs] == [7]


def test_a_mark_refuses_another_plan_or_an_unknown_task(tmp_path: Path) -> None:
    plan, store, _ = failed_run(tmp_path)

    with pytest.raises(QueueMarkError, match="another plan"):
        mark_excluded(plan_of(tmp_path, roots=[tid("b")]), store, "run-1", tid("b"), reason="x")
    with pytest.raises(QueueMarkError, match="not a task of this queue"):
        mark_excluded(plan, store, "run-1", "main.flow.zz", reason="x")
    with pytest.raises(QueueMarkError, match="not queued"):
        mark_excluded(plan, store, "run-2", tid("b"), reason="x")


# --- out of this run ---------------------------------------------------------------------------------------------


def test_a_task_excluded_from_the_run_lets_its_dependents_run(tmp_path: Path) -> None:
    plan, store, io = failed_run(tmp_path)
    io.tables[table_of(plan, "b")] = 1  # what an earlier run left in the table

    mark_excluded(plan, store, "run-1", tid("b"), reason="not needed this period", apply=True)
    work(plan, store, tmp_path, io)

    assert states(store)["b"] == (SKIPPED, EXCLUDED)
    assert states(store)["d"] == (SUCCEEDED, QUEUE)
    assert runs(tmp_path).count("b") == 1
    result = {r.task_id: r for r in queue_report(plan, store, "run-1").results}[tid("b")]
    assert (result.origin, result.reason) == (EXCLUDED, "out of this run: not needed this period")


def test_a_descendant_blocked_by_another_failure_is_blocked_again(tmp_path: Path) -> None:
    plan = plan_of(diamond(tmp_path, fail="b"))
    store = MemoryQueueStore()
    freeze_plan(plan, store, "run-1", now=OPENED)
    io = InMemoryTableIO()
    work(plan, store, tmp_path, io)
    rows = {r.task_id: r for r in store.rows("run-1")}
    store.mark(rows[tid("c")], changes={"state": FAILED, "result": ""}, now=5.0)

    mark_excluded(plan, store, "run-1", tid("b"), reason="not needed", apply=True)
    work(plan, store, tmp_path, io)

    assert states(store)["d"] == (BLOCKED, QUEUE)
    assert runs(tmp_path).count("d") == 0


# --- reopen ------------------------------------------------------------------------------------------------------


def test_reopen_returns_exactly_the_finished_descendants_to_pending(tmp_path: Path) -> None:
    plan = plan_of(diamond(tmp_path))
    store = MemoryQueueStore()
    freeze_plan(plan, store, "run-1", now=OPENED)
    io = InMemoryTableIO()
    work(plan, store, tmp_path, io)

    preview = reopen(plan, store, "run-1", tid("b"))
    assert {c.task_id for c in preview.changes} == {tid("b"), tid("d")}
    assert states(store)["b"] == (SUCCEEDED, QUEUE)

    mark = reopen(plan, store, "run-1", tid("b"), apply=True)
    reopened = {r.task_id: r for r in store.rows("run-1")}

    assert [c.task_id for c in mark.changes] == [tid("d"), tid("b")]
    assert (reopened[tid("b")].state, reopened[tid("b")].claims, reopened[tid("b")].result) == (PENDING, 0, "")
    assert (reopened[tid("d")].state, reopened[tid("d")].owner, reopened[tid("d")].token) == (PENDING, "", "")
    assert states(store)["a"] == (SUCCEEDED, QUEUE)
    assert states(store)["c"] == (SUCCEEDED, QUEUE)

    work(plan, store, tmp_path, io)
    assert sorted(runs(tmp_path)) == ["a", "b", "b", "c", "d", "d"]


def test_reopen_returns_an_outside_or_excluded_mark_to_the_queue(tmp_path: Path) -> None:
    plan, store, _ = failed_run(tmp_path)
    mark_excluded(plan, store, "run-1", tid("b"), reason="not needed", apply=True)

    reopen(plan, store, "run-1", tid("b"), apply=True)

    assert states(store)["b"] == (PENDING, QUEUE)
    assert states(store)["d"] == (PENDING, QUEUE)


def test_reopen_is_refused_while_a_descendant_is_claimed(tmp_path: Path) -> None:
    plan = plan_of(diamond(tmp_path))
    store = MemoryQueueStore()
    rows = {r.task_id: r for r in freeze_plan(plan, store, "run-1", now=OPENED)}
    store.claim(rows[tid("a")], now=1.0, owner="w1", fence="t1", lease_until=9.0)
    store.finish(rows[tid("a")], fence="t1", state=SUCCEEDED, result="", now=2.0)
    store.claim(rows[tid("c")], now=3.0, owner="w2", fence="t2", lease_until=9.0)
    before = store.rows("run-1")

    with pytest.raises(QueueMarkError, match=r"descendant is claimed: main\.flow\.c"):
        reopen(plan, store, "run-1", tid("a"), apply=True)
    assert store.rows("run-1") == before


def test_reopen_refuses_an_unfinished_task_or_a_plan_skip(tmp_path: Path) -> None:
    plan = plan_of(diamond(tmp_path), done=[tid("a")])
    store = MemoryQueueStore()
    rows = {r.task_id: r for r in freeze_plan(plan, store, "run-1", now=OPENED)}
    skipped = next(t for t, r in rows.items() if r.state == SKIPPED)
    pending = next(t for t, r in rows.items() if r.state == PENDING)

    with pytest.raises(QueueMarkError, match="only a finished task"):
        reopen(plan, store, "run-1", skipped, apply=True)
    with pytest.raises(QueueMarkError, match="is pending"):
        reopen(plan, store, "run-1", pending, apply=True)


# --- a row that changed meanwhile ---------------------------------------------------------------------------------


class Racing(MemoryQueueStore):
    """A store where another operator changes ``task``'s row just before this mark reaches it."""

    def __init__(self, task: str) -> None:
        super().__init__()
        self.task = task

    def mark(self, row: QueueRow, *, changes: Mapping[str, object], now: float) -> None:
        if row.task_id == self.task:
            super().mark(row, changes={"result": "another operator"}, now=now - 0.5)
        super().mark(row, changes=changes, now=now)


def test_a_row_changed_since_it_was_read_refuses_and_names_what_was_written(tmp_path: Path) -> None:
    plan = plan_of(diamond(tmp_path, fail="b"))
    store = Racing(tid("d"))
    freeze_plan(plan, store, "run-1", now=OPENED)
    work(plan, store, tmp_path, InMemoryTableIO())
    rows = {r.task_id: r for r in store.rows("run-1")}
    assert rows[tid("d")].state == BLOCKED

    with pytest.raises(QueueMarkError, match=r"main\.flow\.d changed since it was read; .*: main\.flow\.b"):
        mark_excluded(plan, store, "run-1", tid("b"), reason="not needed", apply=True, clock=Clock())
    assert states(store)["d"] == (BLOCKED, QUEUE)


# --- the history reader ------------------------------------------------------------------------------------------


class Recording:
    def __init__(self, found: Sequence[Mapping[str, Any]]) -> None:
        self.found = found
        self.statements: list[str] = []

    def run(self, statement: str, params: Mapping[str, object] | None = None) -> Sequence[Mapping[str, Any]]:
        assert not params
        self.statements.append(statement)
        return self.found


def test_the_statement_history_reads_describe_history_of_the_quoted_table() -> None:
    sql = Recording([{"version": 4, "epoch": 1_700_000_000, "operation": "MERGE"}])

    commits = StatementHistory(sql).commits("main.sales.orders")

    assert commits == [HistoryCommit(4, 1_700_000_000.0, "MERGE")]
    assert sql.statements == [
        "SELECT version, unix_timestamp(timestamp) AS epoch, operation FROM (DESCRIBE HISTORY `main`.`sales`.`orders`)"
    ]
