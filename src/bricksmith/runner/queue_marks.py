"""Operator marks on an open queue: a task done outside it, a task out of this run, a task reopened with its subtree.

Each call reads the run's rows once, checks every precondition, and returns a :class:`QueueMark` listing the row
changes; it writes only with ``apply=True``. A refusal raises :class:`QueueMarkError` and writes nothing. Every write is
one :meth:`~bricksmith.runner.queue.QueueStore.mark`, applied only while the row is still as it was read; a row that
changed meanwhile refuses the rest and names what was already written.

- :func:`mark_outside` records a ``pending``, ``failed`` or ``blocked`` task as ``succeeded`` with the origin
  ``outside``. It needs a reason and a proof: every table the task writes has, in its Delta history, a write after the
  queue opened (:class:`TableHistory`; :class:`StatementHistory` reads ``DESCRIBE HISTORY``).
- :func:`mark_excluded` records such a task as ``skipped`` with the origin ``excluded``; a reason, no proof. A skipped
  dependency satisfies its dependents, as a plan skip does.
- Both return the task's ``blocked`` descendants to ``pending``, so workers restarted on the same run id run them
  and leave the marked task alone; one still blocked by another failure is blocked again by the worker.
- :func:`reopen` returns a finished task (``succeeded``, ``failed``, ``blocked`` or an ``excluded`` skip) and every
  finished descendant to ``pending``, with claims and results cleared; it refuses while any of them is claimed.
- :func:`reopen_states` returns every ``failed`` and/or ``blocked`` task of the run to ``pending`` the same way; it
  needs no plan, since the rows carry their dependencies.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Protocol

from bricksmith.errors import BricksmithError
from bricksmith.runner.queue import (
    BLOCKED,
    CLAIMED,
    EXCLUDED,
    FAILED,
    OUTSIDE,
    PENDING,
    QUEUE,
    SKIPPED,
    SUCCEEDED,
    QueueRow,
)
from bricksmith.runner.report import TaskResult
from bricksmith.storage.sql import quote

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    from bricksmith.plan.model import Plan
    from bricksmith.runner.queue import QueueStore
    from bricksmith.runner.queue_delta import Statements

#: The Delta history operations that write a table's data.
WRITE_OPERATIONS = frozenset({
    "WRITE",
    "MERGE",
    "UPDATE",
    "DELETE",
    "STREAMING UPDATE",
    "COPY INTO",
    "TRUNCATE",
    "CREATE TABLE AS SELECT",
    "REPLACE TABLE AS SELECT",
    "CREATE OR REPLACE TABLE AS SELECT",
})  # fmt: skip
#: The states a mark may start from.
MARKABLE_STATES = (PENDING, FAILED, BLOCKED)
#: The states :func:`reopen` returns to ``pending`` (and a skip with the origin ``excluded``).
FINISHED = (SUCCEEDED, FAILED, BLOCKED)
_RESET: Mapping[str, object] = {
    "state": PENDING, "owner": "", "token": "", "lease_until": 0.0, "claims": 0, "result": "", "origin": QUEUE,
    "reclaims": 0, "suspect": False,
}  # fmt: skip
_UNBLOCK: Mapping[str, object] = {"state": PENDING, "result": "", "origin": QUEUE}


class QueueMarkError(BricksmithError):
    """A mark or reopen was refused: nothing was written, or the message names what was."""

    code = "queue_mark_refused"


@dataclass(frozen=True)
class HistoryCommit:
    """One commit of a table's history: its version, its time in epoch seconds and its operation."""

    version: int
    epoch: float
    operation: str


class TableHistory(Protocol):
    """Reads a table's commit history."""

    def commits(self, table: str) -> Sequence[HistoryCommit]:
        """Return the table's commits, in any order."""
        ...


class StatementHistory:
    """A table's Delta history through ``DESCRIBE HISTORY`` over the queue's statement runner."""

    def __init__(self, sql: Statements) -> None:
        """Bind the runner (a Spark session through ``SparkStatements``, or a SQL warehouse runner)."""
        self.sql = sql

    def commits(self, table: str) -> list[HistoryCommit]:
        """Return the table's commits."""
        statement = (
            "SELECT version, unix_timestamp(timestamp) AS epoch, operation "  # noqa: S608 - a quoted name
            f"FROM (DESCRIBE HISTORY {quote(table)})"
        )
        return [
            HistoryCommit(int(r["version"]), float(r["epoch"]), str(r["operation"])) for r in self.sql.run(statement)
        ]


@dataclass(frozen=True)
class WriteProof:
    """The commit that proves a table was written after the queue opened."""

    table: str
    version: int
    epoch: float
    operation: str

    def to_dict(self) -> dict[str, object]:
        """Return the JSON form."""
        return {"table": self.table, "version": self.version, "epoch": self.epoch, "operation": self.operation}

    def text(self) -> str:
        """Return the one-phrase form."""
        return f"{self.table} version {self.version} ({self.operation} at {_iso(self.epoch)})"


@dataclass(frozen=True)
class RowChange:
    """One row a mark changes: its task, the state read and the state written."""

    task_id: str
    before: str
    after: str

    def to_dict(self) -> dict[str, str]:
        """Return the JSON form."""
        return {"task_id": self.task_id, "before": self.before, "after": self.after}


@dataclass(frozen=True)
class QueueMark:
    """What a mark changes (``applied``: whether it was written), with its reason and proofs."""

    action: str
    run_id: str
    task_id: str
    reason: str
    changes: tuple[RowChange, ...]
    proofs: tuple[WriteProof, ...] = ()
    applied: bool = False

    def to_dict(self) -> dict[str, object]:
        """Return the JSON form."""
        return {
            "action": self.action,
            "run_id": self.run_id,
            "task_id": self.task_id,
            "reason": self.reason,
            "changes": [c.to_dict() for c in self.changes],
            "proofs": [p.to_dict() for p in self.proofs],
            "applied": self.applied,
        }

    def lines(self) -> list[str]:
        """Return the text form: one line per change and proof, then whether it was written."""
        lines = [f"{c.task_id}  {c.before} -> {c.after}" for c in self.changes]
        lines += [f"proof  {p.text()}" for p in self.proofs]
        lines.append("applied" if self.applied else "preview only; pass apply=True to write")
        return lines


def mark_outside(  # noqa: PLR0913 - the queue, the task and the operator's inputs
    plan: Plan,
    store: QueueStore,
    run_id: str,
    task_id: str,
    *,
    reason: str,
    history: TableHistory,
    since: float | None = None,
    apply: bool = False,
    clock: Callable[[], float] = time.time,
) -> QueueMark:
    """Record ``task_id`` as done outside the queue, proven by a write to each of its tables after the queue opened.

    The queue opened at the earliest ``opened`` of its rows, or at ``since`` when given (required for a queue frozen
    before rows recorded it). The proofs are stored in the task's result, with the reason and the origin ``outside``.
    """
    rows = _rows(plan, store, run_id)
    row = _markable(rows, task_id, reason)
    opened = since if since is not None else min(r.opened for r in rows)
    if opened <= 0:
        msg = f"run {run_id} does not record when it opened; pass since= (epoch seconds)"
        raise QueueMarkError(msg)
    proofs = _proofs(plan, task_id, history, opened)
    note = f"done outside the queue: {reason.strip()}; proof: " + "; ".join(p.text() for p in proofs)
    writes = tuple((p.table, p.operation) for p in proofs)
    result = TaskResult(task_id, SUCCEEDED, note, writes=writes, origin=OUTSIDE)
    return _settle(store, rows, row, "outside", reason, result, proofs, apply=apply, clock=clock)


def mark_excluded(  # noqa: PLR0913 - the queue, the task and the operator's inputs
    plan: Plan,
    store: QueueStore,
    run_id: str,
    task_id: str,
    *,
    reason: str,
    apply: bool = False,
    clock: Callable[[], float] = time.time,
) -> QueueMark:
    """Record ``task_id`` as out of this run: ``skipped`` with the origin ``excluded`` and the reason."""
    rows = _rows(plan, store, run_id)
    row = _markable(rows, task_id, reason)
    result = TaskResult(task_id, SKIPPED, f"out of this run: {reason.strip()}", origin=EXCLUDED)
    return _settle(store, rows, row, "excluded", reason, result, (), apply=apply, clock=clock)


def reopen(  # noqa: PLR0913 - the queue, the task and the operator's inputs
    plan: Plan,
    store: QueueStore,
    run_id: str,
    task_id: str,
    *,
    apply: bool = False,
    clock: Callable[[], float] = time.time,
) -> QueueMark:
    """Return ``task_id`` and its finished descendants to ``pending``; refused while any of them is claimed."""
    rows = _rows(plan, store, run_id)
    row = _find(rows, task_id)
    if not _finished(row):
        msg = f"{task_id} is {_describe(row)}; only a finished task (or an excluded one) can be reopened"
        raise QueueMarkError(msg)
    subtree = _descendants(rows, task_id)
    claimed = [r.task_id for r in subtree if r.state == CLAIMED]
    if claimed:
        msg = f"cannot reopen {task_id} while a descendant is claimed: {', '.join(claimed)}"
        raise QueueMarkError(msg)
    targets = [*sorted((r for r in subtree if _finished(r)), key=lambda r: -r.position), row]
    changes = tuple((r, dict(_RESET)) for r in targets)
    return _write(store, "reopen", run_id, task_id, "", changes, (), apply=apply, clock=clock)


def reopen_states(  # noqa: PLR0913 - the queue, the states to reopen and the operator's inputs
    store: QueueStore,
    run_id: str,
    *,
    failed: bool = True,
    blocked: bool = True,
    apply: bool = False,
    clock: Callable[[], float] = time.time,
) -> QueueMark:
    """Return every ``failed`` (with ``failed``) and ``blocked`` (with ``blocked``) task of ``run_id`` to ``pending``.

    Claims, reclaims, the suspect flag, results and origin are cleared, as :func:`reopen` does; dependents are written
    first. Refused without either state, or for a run that is not queued.
    """
    states = tuple(state for state, wanted in ((FAILED, failed), (BLOCKED, blocked)) if wanted)
    if not states:
        msg = "reopen needs failed, blocked or both"
        raise QueueMarkError(msg)
    rows = store.rows(run_id)
    if not rows:
        msg = f"run {run_id} is not queued"
        raise QueueMarkError(msg)
    targets = sorted((r for r in rows if r.state in states), key=lambda r: -r.position)
    changes = tuple((r, dict(_RESET)) for r in targets)
    return _write(store, "reopen", run_id, "", "/".join(states), changes, (), apply=apply, clock=clock)


def _rows(plan: Plan, store: QueueStore, run_id: str) -> list[QueueRow]:
    rows = store.rows(run_id)
    if not rows:
        msg = f"run {run_id} is not queued"
        raise QueueMarkError(msg)
    if {r.plan_fingerprint for r in rows} != {plan.fingerprint}:
        msg = f"run {run_id} is queued from another plan"
        raise QueueMarkError(msg)
    return rows


def _find(rows: Sequence[QueueRow], task_id: str) -> QueueRow:
    found = next((r for r in rows if r.task_id == task_id), None)
    if found is None:
        msg = f"{task_id} is not a task of this queue"
        raise QueueMarkError(msg)
    return found


def _markable(rows: Sequence[QueueRow], task_id: str, reason: str) -> QueueRow:
    row = _find(rows, task_id)
    if not reason.strip():
        msg = f"marking {task_id} needs a reason"
        raise QueueMarkError(msg)
    if row.state not in MARKABLE_STATES:
        msg = f"{task_id} is {_describe(row)}; only a pending, failed or blocked task can be marked"
        raise QueueMarkError(msg)
    return row


def _describe(row: QueueRow) -> str:
    if row.state == CLAIMED:
        return f"claimed by {row.owner}"
    return row.state if row.origin == QUEUE else f"{row.state} ({row.origin})"


def _finished(row: QueueRow) -> bool:
    return row.state in FINISHED or (row.state == SKIPPED and row.origin == EXCLUDED)


def _descendants(rows: Sequence[QueueRow], task_id: str) -> list[QueueRow]:
    """Return every row that depends on ``task_id``, directly or not, in plan order."""
    found: set[str] = {task_id}
    grew = True
    while grew:
        grew = False
        for row in rows:
            if row.task_id not in found and found.intersection(row.depends_on):
                found.add(row.task_id)
                grew = True
    return [r for r in rows if r.task_id in found and r.task_id != task_id]


def _proofs(plan: Plan, task_id: str, history: TableHistory, opened: float) -> tuple[WriteProof, ...]:
    entry = next(e for e in plan.entries if e.task_id == task_id)
    tables = list(dict.fromkeys(t.physical for t in entry.targets))
    if not tables:
        msg = f"{task_id} writes no table, so no history can prove it was done outside"
        raise QueueMarkError(msg)
    proofs: list[WriteProof] = []
    for table in tables:
        try:
            commits = history.commits(table)
        except Exception as error:
            msg = f"cannot read the history of {table}: {error}"
            raise QueueMarkError(msg) from error
        writes = [c for c in commits if c.operation.upper() in WRITE_OPERATIONS and c.epoch > opened]
        if not writes:
            msg = f"{table} has no write in its history after the queue opened ({_iso(opened)})"
            raise QueueMarkError(msg)
        latest = max(writes, key=lambda c: c.version)
        proofs.append(WriteProof(table, latest.version, latest.epoch, latest.operation))
    return tuple(proofs)


def _settle(  # noqa: PLR0913, PLR0917 - the read rows, the marked one and what to write
    store: QueueStore,
    rows: Sequence[QueueRow],
    row: QueueRow,
    action: str,
    reason: str,
    result: TaskResult,
    proofs: tuple[WriteProof, ...],
    *,
    apply: bool,
    clock: Callable[[], float],
) -> QueueMark:
    stored = json.dumps(result.to_dict(), sort_keys=True, separators=(",", ":"))
    mark = {"state": result.state, "origin": result.origin, "result": stored}
    blocked = [r for r in _descendants(rows, row.task_id) if r.state == BLOCKED]
    changes = ((row, mark), *((r, dict(_UNBLOCK)) for r in blocked))
    return _write(store, action, row.run_id, row.task_id, reason, changes, proofs, apply=apply, clock=clock)


def _write(  # noqa: PLR0913, PLR0917 - the mark's identity and its row changes
    store: QueueStore,
    action: str,
    run_id: str,
    task_id: str,
    reason: str,
    changes: Sequence[tuple[QueueRow, Mapping[str, object]]],
    proofs: tuple[WriteProof, ...],
    *,
    apply: bool,
    clock: Callable[[], float],
) -> QueueMark:
    listed = tuple(RowChange(r.task_id, r.state, str(c["state"])) for r, c in changes)
    if apply:
        done: list[str] = []
        for read, change in changes:
            now = clock()
            store.mark(read, changes=change, now=now)
            current = next((r for r in store.rows(run_id) if r.task_id == read.task_id), None)
            if current is None or (current.state, current.updated) != (change["state"], now):
                written = ", ".join(done) or "nothing"
                msg = f"{read.task_id} changed since it was read; written before the refusal: {written}"
                raise QueueMarkError(msg)
            done.append(read.task_id)
    return QueueMark(action, run_id, task_id, reason.strip(), listed, proofs, applied=apply)


def _iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, UTC).isoformat(timespec="seconds")


__all__ = [
    "FINISHED",
    "MARKABLE_STATES",
    "WRITE_OPERATIONS",
    "HistoryCommit",
    "QueueMark",
    "QueueMarkError",
    "RowChange",
    "StatementHistory",
    "TableHistory",
    "WriteProof",
    "mark_excluded",
    "mark_outside",
    "reopen",
    "reopen_states",
]
