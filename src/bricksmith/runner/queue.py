"""A durable task queue for one run of a plan: several workers share it, each task runs once, leases reclaim the lost.

:func:`freeze_plan` writes one row per plan entry into a :class:`QueueStore` (state ``pending``, or ``skipped`` for an
entry the plan skips) with its dependencies, plan position and priority (the longest remaining path of
:func:`bricksmith.runner.schedule.remaining_paths` when durations are given). Freezing the same plan again is a no-op,
so a restarted run continues; another plan under the same run id is refused.

:func:`run_worker` is one worker: it blocks the pending entries whose dependency failed, claims one ready entry under a
lease (a compare-and-set guarded by "pending, or claimed with an expired lease", confirmed by reading back the fresh
fencing token it wrote), runs it with the task worker :func:`bricksmith.runner.execute.run_plan` uses, renews the lease
from a heartbeat thread while it runs and stores the result fenced by the token. A worker that vanishes leaves its row
claimed; once the lease expires another worker reclaims it, and the stale worker can neither renew nor finish it. The
worker returns when no entry is pending or claimed. :func:`queue_report` rebuilds the run's
:class:`~bricksmith.runner.report.RunReport` from the rows.

:class:`MemoryQueueStore` keeps the rows in process (threads as workers); :mod:`bricksmith.runner.queue_delta` keeps
them in a Delta table shared by worker processes.
"""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Protocol

from bricksmith.errors import PlanError, ValidationError
from bricksmith.plan.model import RUN
from bricksmith.runner.report import NOT_RUN, RunReport, TaskResult
from bricksmith.runner.schedule import remaining_paths

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    from bricksmith.plan import Plan, PlanEntry

PENDING = "pending"
CLAIMED = "claimed"
SUCCEEDED = "succeeded"
FAILED = "failed"
BLOCKED = "blocked"
SKIPPED = "skipped"
#: The states a row never leaves.
TERMINAL = (SUCCEEDED, FAILED, BLOCKED, SKIPPED)
#: The default lease of a claim, in seconds.
LEASE_SECONDS = 300.0


@dataclass(frozen=True)
class QueueRow:
    """One plan entry of one run, as the queue stores it."""

    run_id: str
    task_id: str
    position: int
    priority: float
    depends_on: tuple[str, ...]
    plan_fingerprint: str
    state: str = PENDING
    owner: str = ""
    token: str = ""
    lease_until: float = 0.0
    claims: int = 0
    result: str = ""
    updated: float = 0.0

    def claimable(self, now: float) -> bool:
        """Tell whether a worker may claim the row now: pending, or claimed under an expired lease."""
        return self.state == PENDING or (self.state == CLAIMED and self.lease_until < now)


class QueueStore(Protocol):
    """Where the rows live; every update is a compare-and-set on the row's current state."""

    def ensure(self) -> None:
        """Create the storage when it does not exist."""
        ...

    def insert(self, rows: Sequence[QueueRow]) -> None:
        """Add the rows whose ``(run_id, task_id)`` is not stored yet; stored ones are left as they are."""
        ...

    def rows(self, run_id: str) -> list[QueueRow]:
        """Return the run's rows in plan position order."""
        ...

    def claim(self, row: QueueRow, *, now: float, owner: str, fence: str, lease_until: float) -> None:
        """Mark the row claimed by ``owner`` under ``fence`` when it is claimable at ``now``; else change nothing."""
        ...

    def renew(self, row: QueueRow, *, fence: str, lease_until: float, now: float) -> None:
        """Extend the lease when the row is claimed under ``fence``; else change nothing."""
        ...

    def finish(self, row: QueueRow, *, fence: str, state: str, result: str, now: float) -> None:
        """Store the final ``state`` and ``result`` when the row is claimed under ``fence``; else change nothing."""
        ...

    def settle(self, row: QueueRow, *, state: str, result: str, now: float) -> None:
        """Store a final ``state`` on a row that is still pending; else change nothing."""
        ...


class MemoryQueueStore:
    """The rows in process memory, thread safe: workers are threads of one process."""

    def __init__(self) -> None:
        """Start empty."""
        self._rows: dict[tuple[str, str], QueueRow] = {}
        self._lock = threading.Lock()

    def ensure(self) -> None:
        """Nothing to create."""

    def insert(self, rows: Sequence[QueueRow]) -> None:
        """Add the rows not stored yet."""
        with self._lock:
            for row in rows:
                self._rows.setdefault((row.run_id, row.task_id), row)

    def rows(self, run_id: str) -> list[QueueRow]:
        """Return the run's rows in plan position order."""
        with self._lock:
            return sorted((r for (run, _), r in self._rows.items() if run == run_id), key=lambda r: r.position)

    def _swap(self, row: QueueRow, accept: Callable[[QueueRow], bool], **changes: Any) -> None:  # noqa: ANN401
        with self._lock:
            key = (row.run_id, row.task_id)
            current = self._rows.get(key)
            if current is not None and accept(current):
                self._rows[key] = replace(current, **changes)

    def claim(self, row: QueueRow, *, now: float, owner: str, fence: str, lease_until: float) -> None:
        """Claim the row when it is still claimable at ``now``."""
        with self._lock:
            key = (row.run_id, row.task_id)
            current = self._rows.get(key)
            if current is not None and current.claimable(now):
                self._rows[key] = replace(
                    current, state=CLAIMED, owner=owner, token=fence, lease_until=lease_until,
                    claims=current.claims + 1, updated=now,
                )  # fmt: skip

    def renew(self, row: QueueRow, *, fence: str, lease_until: float, now: float) -> None:
        """Extend the lease held under ``fence``."""
        self._swap(row, lambda r: r.state == CLAIMED and r.token == fence, lease_until=lease_until, updated=now)

    def finish(self, row: QueueRow, *, fence: str, state: str, result: str, now: float) -> None:
        """Store the final state of a claim held under ``fence``."""
        self._swap(row, lambda r: r.state == CLAIMED and r.token == fence, state=state, result=result, updated=now)

    def settle(self, row: QueueRow, *, state: str, result: str, now: float) -> None:
        """Store a final state on a pending row."""
        self._swap(row, lambda r: r.state == PENDING, state=state, result=result, updated=now)


def _result_json(result: TaskResult) -> str:
    return json.dumps(result.to_dict(), sort_keys=True, separators=(",", ":"), default=str)


def freeze_plan(
    plan: Plan, store: QueueStore, run_id: str, *, durations: Mapping[str, float] | None = None, now: float = 0.0
) -> list[QueueRow]:
    """Write the plan into the queue as ``run_id`` and return the run's rows.

    Run entries start ``pending``; a skipped entry is ``skipped`` with its reason. With ``durations`` each row's
    priority is its longest remaining path. A run already frozen from the same plan is left as it is (a restart);
    one frozen from another plan fingerprint is refused, as is a plan with errors.
    """
    if plan.errors:
        msg = "the plan has errors and cannot be queued: " + "; ".join(f"{i.code}: {i.message}" for i in plan.errors)
        raise PlanError(msg)
    if not run_id.strip():
        msg = "a queued run needs a run id"
        raise ValidationError(msg)
    store.ensure()
    found = store.rows(run_id)
    if not found:
        runnable = [e for e in plan.entries if e.action == RUN]
        priority = remaining_paths(runnable, durations) if durations is not None else {}
        in_plan = {e.task_id for e in plan.entries}
        store.insert(
            [
                _row(plan, entry, index, run_id=run_id, priority=priority, in_plan=in_plan, now=now)
                for index, entry in enumerate(plan.entries)
            ]
        )
        found = store.rows(run_id)
    other = {r.plan_fingerprint for r in found} - {plan.fingerprint}
    if other or {r.task_id for r in found} != {e.task_id for e in plan.entries}:
        msg = f"run {run_id} is queued from another plan; plan again or use a new run id"
        raise PlanError(msg)
    return found


def _row(  # noqa: PLR0913 - one row's inputs
    plan: Plan,
    entry: PlanEntry,
    index: int,
    *,
    run_id: str,
    priority: Mapping[str, float],
    in_plan: set[str],
    now: float,
) -> QueueRow:
    depends = tuple(d for d in entry.depends_on if d in in_plan)
    row = QueueRow(run_id, entry.task_id, index, priority.get(entry.task_id, 0.0), depends, plan.fingerprint)
    if entry.action == RUN:
        return replace(row, updated=now)
    skipped = TaskResult(entry.task_id, SKIPPED, entry.reason)
    return replace(row, state=SKIPPED, result=_result_json(skipped), updated=now)


def queue_report(plan: Plan, store: QueueStore, run_id: str) -> RunReport:
    """Return the run's report in plan order; an entry still pending or claimed reads ``not-run``."""
    rows = {r.task_id: r for r in store.rows(run_id)}
    results: list[TaskResult] = []
    for entry in plan.entries:
        row = rows.get(entry.task_id)
        if row is not None and row.state in TERMINAL and row.result:
            result = TaskResult.from_dict(json.loads(row.result))
        else:
            result = TaskResult(entry.task_id, NOT_RUN, "still queued")
        results.append(replace(result, period=entry.period.key) if entry.period else result)
    return RunReport(plan.fingerprint, dry_run=False, concurrency=1, results=tuple(results))


__all__ = [
    "BLOCKED",
    "CLAIMED",
    "FAILED",
    "LEASE_SECONDS",
    "PENDING",
    "SKIPPED",
    "SUCCEEDED",
    "TERMINAL",
    "MemoryQueueStore",
    "QueueRow",
    "QueueStore",
    "freeze_plan",
    "queue_report",
]
