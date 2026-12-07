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
import os
import socket
import threading
import time
import uuid
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Protocol

from bricksmith.errors import BricksmithError, PlanError, ValidationError
from bricksmith.plan.model import RUN
from bricksmith.runner.report import NOT_RUN, RunReport, TaskResult
from bricksmith.runner.schedule import remaining_paths

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence
    from pathlib import Path

    from bricksmith.context import ExecutionContext
    from bricksmith.plan import Plan, PlanEntry
    from bricksmith.runner.io import TableIO
    from bricksmith.runner.queue_preflight import QueuePreflight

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


class QueueConflictError(BricksmithError):
    """A store update lost to a concurrent one and its retries ran out; a claim that raises it is simply lost."""

    code = "queue_conflict"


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


def freeze_plan(  # noqa: PLR0913 - the plan, its queue and the opening settings
    plan: Plan,
    store: QueueStore,
    run_id: str,
    *,
    durations: Mapping[str, float] | None = None,
    now: float = 0.0,
    preflight: QueuePreflight | None = None,
) -> list[QueueRow]:
    """Write the plan into the queue as ``run_id`` and return the run's rows.

    Run entries start ``pending``; a skipped entry is ``skipped`` with its reason. With ``durations`` each row's
    priority is its longest remaining path. A run already frozen from the same plan is left as it is (a restart);
    one frozen from another plan fingerprint is refused, as is a plan with errors. With ``preflight``, a new queue
    opens only when the plan passes it (:class:`~bricksmith.runner.queue_preflight.QueuePreflightError` otherwise,
    with no row written); a restart does not run it again.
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
        if preflight is not None:
            preflight.require(plan)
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


@dataclass(frozen=True)
class WorkerSummary:
    """What one worker did: the tasks it ran to a stored result, and those whose lease it lost while running them."""

    worker_id: str
    ran: tuple[str, ...] = ()
    lost: tuple[str, ...] = ()


def default_worker_id() -> str:
    """Return a worker id unique to this process: host, process id and a random suffix."""
    return f"{socket.gethostname()}-{os.getpid()}-{uuid.uuid4().hex[:8]}"


def run_worker(  # noqa: PLR0913 - the run's identity, its store, the lease and the task settings
    plan: Plan,
    store: QueueStore,
    *,
    run_id: str,
    project_root: Path | str,
    execution: ExecutionContext,
    table_io: TableIO,
    worker_id: str | None = None,
    lease_seconds: float = LEASE_SECONDS,
    poll_seconds: float = 1.0,
    clock: Callable[[], float] = time.time,
    wait: Callable[[float], None] = time.sleep,
    **options: Any,  # noqa: ANN401 - the keyword settings of bricksmith.runner.execute.task_worker
) -> WorkerSummary:
    """Claim and run ready tasks of the frozen run ``run_id`` until none is pending or claimed; return what it did.

    ``plan`` must be the plan :func:`freeze_plan` queued (same fingerprint). A ready task is one whose dependencies
    all succeeded or were skipped; the longest priority starts first, ties in plan order. A pending task with a failed
    or blocked dependency is settled ``blocked``. While a task runs a heartbeat renews its lease every third of
    ``lease_seconds``; a worker that stops renewing loses the task to the next worker once the lease expires, and its
    late result is refused. ``options`` are :func:`bricksmith.runner.execute.task_worker`'s (``retry``, ``loader``,
    ``externals``, ``events``, ``input_inspector``, ``revision``).
    """
    from bricksmith.runner.execute import task_worker  # noqa: PLC0415 - execute imports the task machinery

    if lease_seconds <= 0 or poll_seconds < 0:
        msg = "a queue worker needs lease_seconds > 0 and poll_seconds >= 0"
        raise ValidationError(msg)
    owner = worker_id or default_worker_id()
    entries = {e.task_id: e for e in plan.entries}
    execute = task_worker(
        plan, project_root=project_root, execution=execution, table_io=table_io, run_id=run_id, **options
    )
    lease = _Lease(store, owner, lease_seconds, clock)
    ran: list[str] = []
    lost: list[str] = []
    while True:
        rows = _checked_rows(plan, store, run_id)
        if _settle_blocked(store, rows, clock()):
            continue
        if all(r.state in TERMINAL for r in rows):
            return WorkerSummary(owner, tuple(ran), tuple(lost))
        claimed = lease.claim(rows)
        if claimed is None:
            wait(poll_seconds)
            continue
        row, fence = claimed
        result = lease.hold(row, fence, lambda e=entries[row.task_id]: execute(e))
        (ran if lease.finish(row, fence, result) else lost).append(row.task_id)


def _checked_rows(plan: Plan, store: QueueStore, run_id: str) -> list[QueueRow]:
    rows = store.rows(run_id)
    if not rows:
        msg = f"run {run_id} is not queued; freeze the plan first"
        raise PlanError(msg)
    if {r.plan_fingerprint for r in rows} != {plan.fingerprint}:
        msg = f"run {run_id} is queued from another plan; plan again or use a new run id"
        raise PlanError(msg)
    return rows


def _settle_blocked(store: QueueStore, rows: Sequence[QueueRow], now: float) -> bool:
    """Settle as ``blocked`` every pending row with a failed or blocked dependency; tell whether one was found."""
    states = {r.task_id: r.state for r in rows}
    found = False
    for row in rows:
        bad = tuple(d for d in row.depends_on if states.get(d) in (FAILED, BLOCKED))
        if row.state == PENDING and bad:
            blocked = TaskResult(row.task_id, BLOCKED, "dependency did not succeed", blocked_by=bad)
            store.settle(row, state=BLOCKED, result=_result_json(blocked), now=now)
            found = True
    return found


def _ready(rows: Sequence[QueueRow], now: float) -> list[QueueRow]:
    states = {r.task_id: r.state for r in rows}
    ready = [r for r in rows if r.claimable(now) and all(states.get(d) in (SUCCEEDED, SKIPPED) for d in r.depends_on)]
    return sorted(ready, key=lambda r: (-r.priority, r.position))


def _current(store: QueueStore, row: QueueRow) -> QueueRow | None:
    return next((r for r in store.rows(row.run_id) if r.task_id == row.task_id), None)


@dataclass(frozen=True)
class _Lease:
    """One worker's claims: compare-and-set then read back, a heartbeat while running, a fenced finish."""

    store: QueueStore
    owner: str
    seconds: float
    clock: Callable[[], float]

    def claim(self, rows: Sequence[QueueRow]) -> tuple[QueueRow, str] | None:
        """Claim the first ready row this worker wins; ``None`` when there is none to win now."""
        now = self.clock()
        for row in _ready(rows, now):
            fence = uuid.uuid4().hex
            try:
                self.store.claim(row, now=now, owner=self.owner, fence=fence, lease_until=now + self.seconds)
            except QueueConflictError:
                continue
            mine = _current(self.store, row)
            if mine is not None and mine.token == fence:
                return mine, fence
        return None

    def hold(self, row: QueueRow, fence: str, run: Callable[[], TaskResult]) -> TaskResult:
        """Run ``run`` while a heartbeat thread renews the lease; return its result."""
        stop = threading.Event()
        beat = threading.Thread(target=self._beat, args=(row, fence, stop), name="bricksmith-lease", daemon=True)
        beat.start()
        try:
            return run()
        finally:
            stop.set()
            beat.join()

    def _beat(self, row: QueueRow, fence: str, stop: threading.Event) -> None:
        while not stop.wait(self.seconds / 3):
            now = self.clock()
            try:
                self.store.renew(row, fence=fence, lease_until=now + self.seconds, now=now)
            except Exception:  # noqa: BLE001, S112 - a missed renewal only shortens the lease
                continue

    def finish(self, row: QueueRow, fence: str, result: TaskResult) -> bool:
        """Store the result under the fence; tell whether it was stored (``False``: the lease was lost)."""
        state = result.state if result.state in TERMINAL else FAILED
        self.store.finish(row, fence=fence, state=state, result=_result_json(result), now=self.clock())
        mine = _current(self.store, row)
        return mine is not None and mine.token == fence and mine.state == state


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
    "QueueConflictError",
    "QueueRow",
    "QueueStore",
    "WorkerSummary",
    "default_worker_id",
    "freeze_plan",
    "queue_report",
    "run_worker",
]
