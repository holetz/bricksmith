"""A durable task queue for one run of a plan: several workers share it, each task runs once, leases reclaim the lost.

:func:`freeze_plan` writes one row per plan entry into a :class:`QueueStore` (state ``pending``, or ``skipped`` for an
entry the plan skips) with its dependencies, plan position and priority (the longest remaining path of
:func:`bricksmith.runner.schedule.remaining_paths` when durations are given). Freezing the same plan again is a no-op,
so a restarted run continues; another plan under the same run id is refused.

:func:`run_worker` is one worker: it blocks the pending entries whose dependency failed, claims one ready entry under a
lease (a compare-and-set guarded by "pending, or claimed with an expired lease", confirmed by reading back the fresh
fencing token it wrote), runs it with the task worker :func:`bricksmith.runner.execute.run_plan` uses, renews the lease
from a heartbeat thread while it runs and stores the result fenced by the token. A worker that vanishes leaves its row
claimed; once the lease expires another worker reclaims it, and the stale worker can neither renew nor finish it. A
row whose claim is lost a second time is not reclaimed again: it becomes ``suspect`` and runs alone, once (no other
row is claimed while it waits or runs); a suspect whose claim is lost again fails with ``suspect_lost``. The
worker returns when every entry is finished. :func:`queue_report` rebuilds the run's
:class:`~bricksmith.runner.report.RunReport` from the rows.

Every row carries its origin: ``queue`` for a result a worker stored, or an operator mark of
:mod:`bricksmith.runner.queue_marks` (``outside``, ``excluded``), which :meth:`QueueStore.mark` writes as one
conditional update. :func:`queue_report` carries a marked origin into the task's result.

With ``cost_ceiling`` and ``measured_cost`` a worker stops claiming once the run's measured cost exceeds the ceiling
(:attr:`WorkerSummary.stopped`), leaving the rest of the rows for a restart.

With :class:`~bricksmith.runner.ceiling.TaskCeilings` a worker bounds each attempt by its ceiling and retries a task
that exceeded it only once that attempt provably stopped; otherwise it exits its process with
:data:`EXIT_TASK_STILL_RUNNING`, so the retry happens in another process after the lease expires.

:class:`MemoryQueueStore` keeps the rows in process (threads as workers); :mod:`bricksmith.runner.queue_delta` keeps
them in a Delta table shared by worker processes.
"""

from __future__ import annotations

import contextlib
import json
import os
import socket
import threading
import time
import uuid
from dataclasses import dataclass, field, replace
from functools import partial
from typing import TYPE_CHECKING, Any, Protocol

from bricksmith.errors import BricksmithError, PlanError, ValidationError
from bricksmith.ops.events import TASK_FINISHED, WORKER_STARTED, events_of_run
from bricksmith.plan.model import RUN
from bricksmith.runner.report import NOT_RUN, RunReport, TaskResult
from bricksmith.runner.schedule import remaining_paths

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
    from pathlib import Path

    from bricksmith.context import ExecutionContext
    from bricksmith.ops.events import RunEvents
    from bricksmith.ops.notify import AlertNotifier
    from bricksmith.plan.model import Plan, PlanEntry
    from bricksmith.runner.ceiling import TaskCeilings
    from bricksmith.runner.fingerprint import FingerprintRecorder
    from bricksmith.runner.io import TableIO
    from bricksmith.runner.milestones import MilestoneGate
    from bricksmith.runner.queue_preflight import QueuePreflight
    from bricksmith.runner.queue_revision import RevisionDecision, RevisionPolicy
    from bricksmith.runner.startup import WorkerStartup

PENDING = "pending"
CLAIMED = "claimed"
SUCCEEDED = "succeeded"
FAILED = "failed"
BLOCKED = "blocked"
SKIPPED = "skipped"
#: A row whose claim was lost twice: it waits to run alone, once.
SUSPECT = "suspect"
#: The states a row never leaves.
TERMINAL = (SUCCEEDED, FAILED, BLOCKED, SKIPPED)
#: The origin of a row a worker stored, or that nobody marked.
QUEUE = "queue"
#: The origin of a task an operator recorded as done outside the queue.
OUTSIDE = "outside"
#: The origin of a task an operator took out of this run.
EXCLUDED = "excluded"
#: The fields :meth:`QueueStore.mark` may change.
MARKABLE = frozenset({"state", "result", "origin", "owner", "token", "lease_until", "claims", "reclaims", "suspect"})
#: The default lease of a claim, in seconds.
LEASE_SECONDS = 300.0
#: The exit code of a worker process whose timed-out task did not stop: restart a worker; the lease expires on its own.
EXIT_TASK_STILL_RUNNING = 75
#: The error code of a task result that exceeded its ceiling.
TASK_TIMEOUT = "task_timeout"
#: The reclaim that would make a row suspect instead: a claim lost this many times is not taken over again.
SUSPECT_RECLAIMS = 2
#: The error code of a suspect whose claim was lost again.
SUSPECT_LOST = "suspect_lost"
#: The error code of a task claimed more often than its attempt budget allows.
ATTEMPTS_EXHAUSTED = "attempts_exhausted"


class QueueConflictError(BricksmithError):
    """A store update lost to a concurrent one and its retries ran out; a claim that raises it is simply lost."""

    code = "queue_conflict"


class TaskStillRunningError(BricksmithError):
    """A timed-out task did not stop and the process did not exit; the worker refuses to claim anything more."""

    code = "task_still_running"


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
    origin: str = QUEUE
    opened: float = 0.0
    reclaims: int = 0
    suspect: bool = False
    revision: str = ""

    def claimable(self, now: float) -> bool:
        """Tell whether a worker may claim the row now.

        Pending or suspect, or claimed under an expired lease when taking it over is not its
        :data:`SUSPECT_RECLAIMS`-th reclaim and the row is not a suspect already.
        """
        if self.state in (PENDING, SUSPECT):
            return True
        return self.lost(now) and not self.suspect and self.reclaims + 1 < SUSPECT_RECLAIMS

    def lost(self, now: float) -> bool:
        """Tell whether the row is claimed under a lease that expired before ``now``."""
        return self.state == CLAIMED and self.lease_until < now

    def live(self, now: float) -> bool:
        """Tell whether the row is claimed under a lease still running at ``now``."""
        return self.state == CLAIMED and self.lease_until >= now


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
        """Mark the row claimed by ``owner`` under ``fence`` when :meth:`QueueRow.claimable` at ``now``; else nothing.

        Taking over an expired claim counts one more ``reclaims``.
        """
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

    def mark(self, row: QueueRow, *, changes: Mapping[str, object], now: float) -> None:
        """Apply ``changes`` (fields of :data:`MARKABLE`) when the row's state and ``updated`` are still ``row``'s.

        Else change nothing; the caller reads the row back to know whether its mark won.
        """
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
                    claims=current.claims + 1, reclaims=current.reclaims + (current.state == CLAIMED), updated=now,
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

    def mark(self, row: QueueRow, *, changes: Mapping[str, object], now: float) -> None:
        """Apply ``changes`` when the row's state and ``updated`` are still ``row``'s."""
        fields = markable_changes(changes)
        self._swap(row, lambda r: (r.state, r.updated) == (row.state, row.updated), **fields, updated=now)


def markable_changes(changes: Mapping[str, object]) -> dict[str, object]:
    """Return ``changes`` as a dictionary; a field outside :data:`MARKABLE` is refused."""
    unknown = sorted(set(changes) - MARKABLE)
    if unknown:
        msg = f"a queue mark cannot change {', '.join(unknown)}"
        raise ValidationError(msg)
    return dict(changes)


def _result_json(result: TaskResult) -> str:
    return json.dumps(result.to_dict(), sort_keys=True, separators=(",", ":"), default=str)


def freeze_plan(  # noqa: PLR0913 - the plan, its queue and the opening settings
    plan: Plan,
    store: QueueStore,
    run_id: str,
    *,
    durations: Mapping[str, float] | None = None,
    now: float | None = None,
    preflight: QueuePreflight | None = None,
    runlog: Path | None = None,
    alive: Callable[[str], bool | None] | None = None,
    milestones: MilestoneGate | None = None,
    revision: str = "",
    fingerprints: FingerprintRecorder | None = None,
) -> list[QueueRow]:
    """Write the plan into the queue as ``run_id`` and return the run's rows.

    Run entries start ``pending``; a skipped entry is ``skipped`` with its reason. With ``durations`` each row's
    priority is its longest remaining path. Every row records ``now`` (default: the wall clock) as the time the queue
    opened, which :mod:`bricksmith.runner.queue_marks` compares with a table's history. A run already frozen from the
    same plan is left as it is (a restart); one frozen from another plan fingerprint is refused, as is a plan with
    errors. With ``preflight``, a new queue opens only when the plan passes it
    (:class:`~bricksmith.runner.queue_preflight.QueuePreflightError` otherwise, with no row written); a restart does
    not run it again. With ``milestones`` (:class:`~bricksmith.runner.milestones.MilestoneGate`), a new queue opens only
    when every required milestone stands for the gate's period
    (:class:`~bricksmith.runner.milestones.MilestonesMissingError` names the missing ones, with no row written); it is
    checked before the preflight, and a restart does not check it again.

    ``revision`` (a commit or an artifact version) is the code revision the queue opens with, stamped on every row it
    inserts; a restart keeps the stored one. Without it the rows carry ``""``: the revision is unrecorded and a
    worker's revision policy (:mod:`bricksmith.runner.queue_revision`) does not apply.

    ``fingerprints`` (:class:`~bricksmith.runner.fingerprint.FingerprintRecorder`) records the plan's external inputs
    and the plan itself as the run's fingerprint record when a new queue opens, after the gates and before the rows are
    written (a store that cannot save refuses the open); a restart records nothing, so the record keeps the inputs the
    first opening saw. ``bricksmith run stale`` reads it.

    Opening and adopting both run the reaper (:func:`bricksmith.runner.queue_reap.reap_queue`, applied at ``now``):
    claims of dead workers go to ``suspect`` and, with ``runlog`` (the project's run log store), run records whose
    process ended are closed as ``abandoned``. ``alive`` replaces the process probe
    (:func:`~bricksmith.runner.queue_reap.process_alive`).
    """
    if plan.errors:
        msg = "the plan has errors and cannot be queued: " + "; ".join(f"{i.code}: {i.message}" for i in plan.errors)
        raise PlanError(msg)
    if not run_id.strip():
        msg = "a queued run needs a run id"
        raise ValidationError(msg)
    stamp = time.time() if now is None else now
    store.ensure()
    found = store.rows(run_id)
    if not found:
        if milestones is not None:
            milestones.require()
        if preflight is not None:
            preflight.require(plan)
        if fingerprints is not None:
            fingerprints.record(plan, run_id, now=stamp)
        runnable = [e for e in plan.entries if e.action == RUN]
        priority = remaining_paths(runnable, durations) if durations is not None else {}
        in_plan = {e.task_id for e in plan.entries}
        store.insert(
            [
                _row(
                    plan, entry, index, run_id=run_id, priority=priority, in_plan=in_plan, now=stamp, revision=revision
                )
                for index, entry in enumerate(plan.entries)
            ]
        )
        found = store.rows(run_id)
    other = {r.plan_fingerprint for r in found} - {plan.fingerprint}
    if other or {r.task_id for r in found} != {e.task_id for e in plan.entries}:
        msg = f"run {run_id} is queued from another plan; plan again or use a new run id"
        raise PlanError(msg)
    from bricksmith.runner.queue_reap import process_alive, reap_queue  # noqa: PLC0415 - the reaper imports this module

    reap = reap_queue(store, run_id, now=stamp, alive=alive or process_alive, runlog=runlog, apply=True)
    return store.rows(run_id) if reap.changes else found


def _row(  # noqa: PLR0913 - one row's inputs
    plan: Plan,
    entry: PlanEntry,
    index: int,
    *,
    run_id: str,
    priority: Mapping[str, float],
    in_plan: set[str],
    now: float,
    revision: str,
) -> QueueRow:
    depends = tuple(d for d in entry.depends_on if d in in_plan)
    row = QueueRow(
        run_id, entry.task_id, index, priority.get(entry.task_id, 0.0), depends, plan.fingerprint, opened=now,
        revision=revision,
    )  # fmt: skip
    if entry.action == RUN:
        return replace(row, updated=now)
    skipped = TaskResult(entry.task_id, SKIPPED, entry.reason)
    return replace(row, state=SKIPPED, result=_result_json(skipped), updated=now)


@dataclass(frozen=True)
class AttemptBudget:
    """How many claims a run may spend: ``task`` per row, ``queue`` over all its rows; ``None`` is unbounded."""

    task: int | None = None
    queue: int | None = None

    def __post_init__(self) -> None:
        """Refuse a budget below one claim."""
        if any(value is not None and value < 1 for value in (self.task, self.queue)):
            msg = "an attempt budget needs task >= 1 and queue >= 1 when set"
            raise ValidationError(msg)

    def queue_spent(self, rows: Sequence[QueueRow]) -> bool:
        """Tell whether the run's claims reached the queue budget."""
        return self.queue is not None and sum(r.claims for r in rows) >= self.queue

    def task_spent(self, row: QueueRow) -> bool:
        """Tell whether the claim just taken on ``row`` is beyond the task budget."""
        return self.task is not None and row.claims > self.task


@dataclass(frozen=True)
class WorkerSummary:
    """What one worker did: the tasks it ran to a stored result, those whose lease it lost, those that timed out.

    A task whose timeout was stored as its final failure is in ``ran`` and in ``timed_out``. ``exhausted`` tells that
    the worker stopped because the run reached its queue attempt budget, leaving the rest unfinished. ``stopped`` holds
    the reason (``cost ceiling of N reached``) when the worker stopped claiming on its cost ceiling, else ``""``; the
    rest stays unfinished and a restart continues it. ``revision`` is
    the worker's code-revision decision (:mod:`bricksmith.runner.queue_revision`); it is a record of the run, not one of
    the tallies, so two summaries compare equal whatever it holds. ``startup`` is the worker's startup record
    (:class:`~bricksmith.runner.startup.WorkerStartup`) once it made its first claim, when it was given one.
    ``sink_failures`` counts the events that could not be built or that the event sink raised on while the worker ran
    (workers that share one :class:`~bricksmith.ops.events.RunEvents` share its count); above zero, the run log may
    lack part of the run. ``startup`` and ``sink_failures`` are not compared either.
    """

    worker_id: str
    ran: tuple[str, ...] = ()
    lost: tuple[str, ...] = ()
    timed_out: tuple[str, ...] = ()
    exhausted: bool = False
    revision: RevisionDecision | None = field(default=None, compare=False)
    stopped: str = ""
    startup: WorkerStartup | None = field(default=None, compare=False)
    sink_failures: int = field(default=0, compare=False)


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
    ceilings: TaskCeilings | None = None,
    cancel: Callable[[str], object] | None = None,
    exit_process: Callable[[int], object] = os._exit,
    budget: AttemptBudget | None = None,
    revision_policy: RevisionPolicy | None = None,
    worker_class: str | None = None,
    cost_ceiling: float | None = None,
    measured_cost: Callable[[], float] | None = None,
    notifier: AlertNotifier | None = None,
    startup: WorkerStartup | None = None,
    **options: Any,  # noqa: ANN401 - the keyword settings of bricksmith.runner.execute.task_worker
) -> WorkerSummary:
    """Claim and run ready tasks of the frozen run ``run_id`` until none is pending or claimed; return what it did.

    ``plan`` must be the plan :func:`freeze_plan` queued (same fingerprint). A ready task is one whose dependencies
    all succeeded or were skipped; the longest priority starts first, ties in plan order. A pending task with a failed
    or blocked dependency is settled ``blocked``. While a task runs a heartbeat renews its lease every third of
    ``lease_seconds``; a worker that stops renewing loses the task to the next worker once the lease expires, and its
    late result is refused. ``options`` are :func:`bricksmith.runner.execute.task_worker`'s (``retry``, ``loader``,
    ``externals``, ``events``, ``input_inspector``, ``revision``).

    With ``ceilings`` each claim is an attempt (the row's claim count) bounded by
    :meth:`~bricksmith.runner.ceiling.TaskCeilings.seconds`, and the task runs on a thread of its own. When it exceeds
    the ceiling the worker calls ``cancel(task_id)`` (when given, e.g. to cancel the task's Spark job group) and waits
    up to the policy's ``stop_grace_seconds`` for the thread to end. Ended: its late result is discarded and the claim
    is released for the next attempt, or, at ``max_attempts``, the task fails with the error code ``task_timeout``.
    Still running: the worker calls ``exit_process(EXIT_TASK_STILL_RUNNING)`` (default :func:`os._exit`), so no second
    attempt ever starts in a process where the first may still write; should that call return,
    :class:`TaskStillRunningError` is raised. A claim past ``max_attempts`` fails without running.

    With ``budget`` a claim beyond :attr:`AttemptBudget.task` fails the task with the error code
    ``attempts_exhausted`` without running it, and once the run's claims reach :attr:`AttemptBudget.queue` the worker
    claims nothing more and returns with ``exhausted`` set.

    With a ``cost_ceiling`` (the ``[ops.budgets] max_run_cost``, in the list-price currency) and a ``measured_cost``
    (the run's cost so far, supplied by the caller) the worker checks the cost before each claim, as
    :func:`bricksmith.runner.execute.run_plan` does: once it exceeds the ceiling nothing more is claimed, the
    ``run_cost_ceiling`` alert goes through ``notifier`` when one is set, and the worker returns with ``stopped`` set to
    ``cost ceiling of N reached``. The rows stay unfinished, so a restart (or another worker) continues them, and a task
    already running is not interrupted. A ceiling that is not positive, or without a measure, is refused before any
    claim.

    Before any claim the worker compares its code revision (``options['revision']``, else the Git commit of
    ``project_root``) with the one the queue opened with, and follows ``revision_policy`` (default ``refuse``) when they
    differ (:func:`bricksmith.runner.queue_revision.decide`): refused, it returns at once with no claim; adopted, it
    runs the frozen rows with ``plan``'s entries; pinned, with the opening revision's plan and code. The decision is
    logged and returned on ``WorkerSummary.revision``.

    With ``worker_class`` the worker claims only rows whose plan entry declares that class (``ops = {"worker_class":
    NAME}``, default ``default``; :func:`bricksmith.runner.simulate.worker_class`) and returns once none of them is left
    unfinished, so a multi-node worker never takes a light task and a light worker never takes the exclusive one.
    Without it the worker claims any row and returns when every row is finished.

    ``options['events']`` is a sink, or a :class:`~bricksmith.ops.events.RunEvents` made for this run and for the plan
    the worker runs; one made for another is refused before any claim. Every event of the worker goes through it. An
    event that cannot be built or delivered never fails a claim: it is counted on ``WorkerSummary.sink_failures``.
    A task the queue ends itself (blocked, lost as a suspect, past its budget or its ceiling) has its ``task_finished``
    from the worker whose write the store confirmed, and from no other; the event names that worker in ``settled_by``
    unless it ran the last attempt.

    With ``startup`` (the instants a submitter and the entrypoint knew, see :mod:`bricksmith.runner.startup`) the worker
    stamps its first successful claim, emits one ``worker_started`` event with the record through ``options['events']``
    and returns the record on ``WorkerSummary.startup``; a worker that claims nothing emits nothing.
    """
    from bricksmith.runner.execute import (  # noqa: PLC0415 - execute imports the task machinery
        check_cost_limits,
        task_worker,
    )
    from bricksmith.runner.queue_revision import decide  # noqa: PLC0415 - the policy imports this module
    from bricksmith.runner.simulate import worker_class as class_of  # noqa: PLC0415 - simulate imports this module
    from bricksmith.storage.provenance import code_revision  # noqa: PLC0415 - only a worker reads the commit

    if lease_seconds <= 0 or poll_seconds < 0:
        msg = "a queue worker needs lease_seconds > 0 and poll_seconds >= 0"
        raise ValidationError(msg)
    check_cost_limits(cost_ceiling, measured_cost)
    owner = worker_id or default_worker_id()
    running = options.get("revision") or code_revision(str(project_root))
    setup = decide(store.rows(run_id), plan, project_root, running=running, worker=owner, policy=revision_policy)
    if setup.decision.refused:
        return WorkerSummary(owner, revision=setup.decision)
    plan, project_root, options["revision"] = setup.plan, setup.root, setup.revision
    options["events"] = stream = events_of_run(
        options.get("events"), plan.fingerprint, run_id=run_id, environment=execution.environment
    )
    entries = {e.task_id: e for e in plan.entries}
    mine = {t for t, e in entries.items() if worker_class is None or class_of(e) == worker_class}
    execute = task_worker(
        plan, project_root=project_root, execution=execution, table_io=table_io, run_id=run_id, **options
    )
    lease = _Lease(store, owner, lease_seconds, clock)
    ran: list[str] = []
    lost: list[str] = []
    timed_out: list[str] = []
    stop = _cost_stop(cost_ceiling, measured_cost, run_id, notifier)
    stamp = _StartupStamp(startup, owner, worker_class, clock, stream)
    settled = _SettledEvents(stream, entries, owner)
    while True:
        rows = _checked_rows(setup.fingerprint, store, run_id)
        if _settle_blocked(store, rows, clock(), settled) or settle_lost(store, rows, clock(), settled):
            continue
        finished = all(r.state in TERMINAL for r in rows if r.task_id in mine)
        why = "" if finished else stop()
        if finished or why or (budget is not None and budget.queue_spent(rows)):
            tallies = (tuple(ran), tuple(lost), tuple(timed_out))
            return WorkerSummary(
                owner,
                *tallies,
                exhausted=not (finished or why),
                revision=setup.decision,
                stopped=why,
                startup=stamp.record,
                sink_failures=stamp.sink_failures(),
            )
        claimed = lease.claim(rows, mine)
        if claimed is None:
            wait(poll_seconds)
            continue
        row, fence = claimed
        stamp.claimed()
        result, decided = _outcome(
            lease, row, fence, partial(execute, entries[row.task_id]),
            budget=budget, ceilings=ceilings, cancel=cancel, timed_out=timed_out, exit_process=exit_process,
        )  # fmt: skip
        if result is not None:
            stored = lease.finish(row, fence, result, settled if decided else None)
            (ran if stored else lost).append(row.task_id)


def _outcome(  # noqa: PLR0913 - the claim, its task and the settings that bound it
    lease: _Lease,
    row: QueueRow,
    fence: str,
    run: Callable[[], TaskResult],
    *,
    budget: AttemptBudget | None,
    ceilings: TaskCeilings | None,
    cancel: Callable[[str], object] | None,
    timed_out: list[str],
    exit_process: Callable[[int], object],
) -> tuple[TaskResult | None, bool]:
    """Run the claim and return its result to store, and whether the queue decided it: the task logged any other.

    ``None``: the claim was released for the next attempt.
    """
    if budget is not None and budget.task_spent(row):
        return _exhausted(row.task_id, budget), True
    if ceilings is None:
        return lease.hold(row, fence, run), False
    attempt = _bounded(lease, row, fence, run, ceilings, cancel)
    return _settle_attempt(lease, row, fence, attempt, timed_out, exit_process), attempt.timed_out


@dataclass(frozen=True)
class _SettledEvents:
    """Logs the end of a task that the queue decided; called only once the store confirmed this worker's write."""

    events: RunEvents | None
    entries: Mapping[str, PlanEntry]
    owner: str

    def __call__(self, result: TaskResult) -> None:
        """Emit the task's ``task_finished``.

        A result with no measured time ran no attempt here: it says who settled it, and carries no duration.
        """
        if self.events is None:
            return
        fields: dict[str, object] = {"blocked_by": list(result.blocked_by), "reason": result.reason}
        if not result.seconds:
            fields["settled_by"] = self.owner
        self.events.emit(
            TASK_FINISHED,
            task_id=result.task_id,
            attempt=result.attempts,
            targets=tuple(t.physical for t in self.entries[result.task_id].targets),
            seconds=result.seconds or None,
            state=result.state,
            error=result.error,
            fields=fields,
        )


@dataclass
class _StartupStamp:
    """A worker's startup record, stamped at its first claim and emitted once, and the failures of its events."""

    given: WorkerStartup | None
    owner: str
    worker_class: str | None
    clock: Callable[[], float]
    events: RunEvents | None
    record: WorkerStartup | None = None
    failed_before: int = field(init=False)

    def __post_init__(self) -> None:
        """Keep the failures the events already had: a given ``RunEvents`` may have been used before this worker."""
        self.failed_before = self.events.sink_failures if self.events is not None else 0

    def sink_failures(self) -> int:
        """Return how many events were not fully delivered since the worker started."""
        return self.events.sink_failures - self.failed_before if self.events is not None else 0

    def claimed(self) -> None:
        """Stamp the first claim now, on the first call only; without a given record nothing is stamped."""
        if self.given is None or self.record is not None:
            return
        found = self.given.claimed(self.clock())
        self.record = replace(found, worker_id=self.owner, worker_class=self.worker_class or found.worker_class)
        if self.events is not None:
            self.events.emit(WORKER_STARTED, fields=self.record.to_dict())


def _cost_stop(
    cost_ceiling: float | None, measured_cost: Callable[[], float] | None, run_id: str, notifier: AlertNotifier | None
) -> Callable[[], str]:
    """Return the check a worker runs before each claim: the reason it must stop on its cost ceiling, else ``""``."""
    from bricksmith.runner.execute import cost_stop_reason  # noqa: PLC0415 - execute imports the task machinery

    if cost_ceiling is None or measured_cost is None:
        return lambda: ""
    return lambda: cost_stop_reason(cost_ceiling, measured_cost, run_id=run_id, notifier=notifier) or ""


def _settle_attempt(  # noqa: PLR0913, PLR0917 - the claim, its bounded attempt and the worker's tallies
    lease: _Lease,
    row: QueueRow,
    fence: str,
    attempt: _Attempt,
    timed_out: list[str],
    exit_process: Callable[[int], object],
) -> TaskResult | None:
    """Return the bounded attempt's result to store, or ``None`` once the claim was released for the next attempt.

    An attempt that did not stop ends the process (:data:`EXIT_TASK_STILL_RUNNING`), or raises when that returns.
    """
    if attempt.timed_out:
        timed_out.append(row.task_id)
    if not attempt.stopped:
        exit_process(EXIT_TASK_STILL_RUNNING)
        msg = f"{row.task_id} exceeded its ceiling and did not stop; this process must not claim again"
        raise TaskStillRunningError(msg)
    if attempt.result is None:
        lease.release(row, fence)
    return attempt.result


def _exhausted(task_id: str, budget: AttemptBudget) -> TaskResult:
    message = f"claimed more than its budget of {budget.task} attempts"
    error = {"code": ATTEMPTS_EXHAUSTED, "message": message, "type": "AttemptsExhausted"}
    return TaskResult(task_id, FAILED, message, attempts=budget.task or 0, error=error)


def _checked_rows(fingerprint: str, store: QueueStore, run_id: str) -> list[QueueRow]:
    rows = store.rows(run_id)
    if not rows:
        msg = f"run {run_id} is not queued; freeze the plan first"
        raise PlanError(msg)
    if {r.plan_fingerprint for r in rows} != {fingerprint}:
        msg = f"run {run_id} is queued from another plan; plan again or use a new run id"
        raise PlanError(msg)
    return rows


def _stamped(result: str) -> str:
    """Return a stored result with a stamp of its own.

    Two workers settle one row with the same state and result, maybe at the same clock reading: only the stamp tells
    whose write the store holds (:func:`_holds`). A reader of the result ignores it.
    """
    return json.dumps({**json.loads(result), "stamp": uuid.uuid4().hex}, sort_keys=True, separators=(",", ":"))


def _holds(store: QueueStore, row: QueueRow, result: str) -> bool:
    """Tell whether the store holds this ``result`` for the row."""
    mine = _current(store, row)
    return mine is not None and mine.result == result


def _settle_blocked(
    store: QueueStore, rows: Sequence[QueueRow], now: float, settled: Callable[[TaskResult], None]
) -> bool:
    """Settle as ``blocked`` every pending row with a failed or blocked dependency; tell whether one was found.

    ``settled`` is called with the result of each row this worker settled.
    """
    states = {r.task_id: r.state for r in rows}
    found = False
    for row in rows:
        bad = tuple(d for d in row.depends_on if states.get(d) in (FAILED, BLOCKED))
        if row.state == PENDING and bad:
            blocked = TaskResult(row.task_id, BLOCKED, "dependency did not succeed", blocked_by=bad)
            result = _stamped(_result_json(blocked))
            store.settle(row, state=BLOCKED, result=result, now=now)
            if _holds(store, row, result):
                settled(blocked)
            found = True
    return found


def lost_claim(row: QueueRow, *, immediate: bool = False) -> dict[str, object] | None:
    """Return the changes that settle the lost claim ``row``, or ``None`` when another worker may simply take it over.

    A suspect fails with :data:`SUSPECT_LOST`; a claim lost for the :data:`SUSPECT_RECLAIMS`-th time (or at once with
    ``immediate``, the reaper's rule) becomes ``suspect`` with its owner, token and lease cleared.
    """
    if row.suspect:
        message = "its claim was lost again while it ran alone as a suspect"
        error = {"code": SUSPECT_LOST, "message": message, "type": "SuspectLost"}
        result = TaskResult(row.task_id, FAILED, message, attempts=row.claims, error=error)
        return {"state": FAILED, "result": _result_json(result), "owner": "", "token": "", "lease_until": 0.0}
    if immediate or row.reclaims + 1 >= SUSPECT_RECLAIMS:
        return {
            "state": SUSPECT, "suspect": True, "reclaims": row.reclaims + 1, "owner": "", "token": "",
            "lease_until": 0.0,
        }  # fmt: skip
    return None


def settle_lost(
    store: QueueStore, rows: Sequence[QueueRow], now: float, settled: Callable[[TaskResult], None] | None = None
) -> bool:
    """Settle every lost claim that may not be taken over (:func:`lost_claim`); tell whether one was written.

    ``settled`` is called with the result of each row this call failed, once the store confirmed the write.
    """
    found = False
    for row in rows:
        changes = lost_claim(row) if row.lost(now) else None
        if changes is None:
            continue
        found = True
        if changes["state"] != FAILED:
            store.mark(row, changes=changes, now=now)
            continue
        result = _stamped(str(changes["result"]))
        store.mark(row, changes={**changes, "result": result}, now=now)
        if settled is not None and _holds(store, row, result):
            settled(TaskResult.from_dict(json.loads(result)))
    return found


def _ready(rows: Sequence[QueueRow], now: float) -> list[QueueRow]:
    """Return the rows a worker may claim now, best first; a suspect runs alone, so it waits for no live claim."""
    if any(r.suspect and r.live(now) for r in rows):
        return []
    states = {r.task_id: r.state for r in rows}
    ready = [r for r in rows if r.claimable(now) and all(states.get(d) in (SUCCEEDED, SKIPPED) for d in r.depends_on)]
    suspects = [r for r in ready if r.state == SUSPECT]
    if suspects:
        ready = [] if any(r.live(now) for r in rows) else suspects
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

    def claim(self, rows: Sequence[QueueRow], among: Collection[str] | None = None) -> tuple[QueueRow, str] | None:
        """Claim the first ready row this worker wins, among the task ids ``among`` when given; else ``None``.

        A suspect row this worker loses ends the search: a suspect runs alone, so another worker's suspect run has
        started and the rows read here are stale.
        """
        now = self.clock()
        for row in _ready(rows, now):
            if among is not None and row.task_id not in among:
                continue
            fence = uuid.uuid4().hex
            try:
                self.store.claim(row, now=now, owner=self.owner, fence=fence, lease_until=now + self.seconds)
            except QueueConflictError:
                if row.state == SUSPECT:
                    return None
                continue
            mine = _current(self.store, row)
            if mine is not None and mine.token == fence:
                if row.state == SUSPECT and self._rival(row, now):
                    self.release(mine, fence)  # a suspect runs alone: another worker's claim came in between
                    return None
                return mine, fence
            if row.state == SUSPECT:
                return None  # a suspect runs alone: the winner is live now, and this snapshot is stale
        return None

    def _rival(self, row: QueueRow, now: float) -> bool:
        """Tell whether a fresh read shows a live claim of another row: a worker of another class got in beside it."""
        return any(r.task_id != row.task_id and r.live(now) for r in self.store.rows(row.run_id))

    def hold(self, row: QueueRow, fence: str, run: Callable[[], TaskResult]) -> TaskResult:
        """Run ``run`` while a heartbeat thread renews the lease; return its result."""
        with self.held(row, fence):
            return run()

    @contextlib.contextmanager
    def held(self, row: QueueRow, fence: str) -> Iterator[None]:
        """Renew the lease from a heartbeat thread for as long as the block runs."""
        stop = threading.Event()
        beat = threading.Thread(target=self._beat, args=(row, fence, stop), name="bricksmith-lease", daemon=True)
        beat.start()
        try:
            yield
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

    def finish(
        self, row: QueueRow, fence: str, result: TaskResult, settled: Callable[[TaskResult], None] | None = None
    ) -> bool:
        """Store the result under the fence; tell whether it was stored (``False``: the lease was lost).

        ``settled`` is called with the result once it was.
        """
        state = result.state if result.state in TERMINAL else FAILED
        self.store.finish(row, fence=fence, state=state, result=_result_json(result), now=self.clock())
        mine = _current(self.store, row)
        stored = mine is not None and mine.token == fence and mine.state == state
        if stored and settled is not None:
            settled(result)
        return stored

    def release(self, row: QueueRow, fence: str) -> None:
        """Give the claim up at once: store the row back as waiting under the fence; the next claim is no reclaim."""
        waiting = SUSPECT if row.suspect else PENDING
        self.store.finish(row, fence=fence, state=waiting, result="", now=self.clock())


@dataclass(frozen=True)
class _Attempt:
    """One bounded attempt: its result to store (``None``: release the claim), and whether its thread ended."""

    result: TaskResult | None
    timed_out: bool = False
    stopped: bool = True


def _timeout(task_id: str, attempt: int, message: str, seconds: float = 0.0) -> TaskResult:
    error = {"code": TASK_TIMEOUT, "message": message, "type": "TaskTimeout"}
    return TaskResult(task_id, FAILED, message, attempts=attempt, error=error, seconds=seconds)


def _bounded(  # noqa: PLR0913, PLR0917 - the claim, its task and the ceiling settings
    lease: _Lease,
    row: QueueRow,
    fence: str,
    run: Callable[[], TaskResult],
    ceilings: TaskCeilings,
    cancel: Callable[[str], object] | None,
) -> _Attempt:
    """Run the claim's attempt under its ceiling; on timeout cancel it and wait the grace for its thread to end."""
    policy = ceilings.policy
    attempt = max(row.claims, 1)
    if attempt > policy.max_attempts:
        message = f"exceeded its ceiling on {policy.max_attempts} attempts"
        return _Attempt(_timeout(row.task_id, policy.max_attempts, message), timed_out=True)
    limit = ceilings.seconds(row.task_id, attempt)
    done: list[TaskResult] = []
    failure: list[BaseException] = []

    def target() -> None:
        try:
            done.append(run())
        except BaseException as error:  # noqa: BLE001 - raised again on the worker thread
            failure.append(error)

    thread = threading.Thread(target=target, name=f"bricksmith-task-{row.task_id}", daemon=True)
    with lease.held(row, fence):
        thread.start()
        thread.join(limit)
        if not thread.is_alive():
            if failure:
                raise failure[0]
            return _Attempt(done[0])
        if cancel is not None:
            with contextlib.suppress(Exception):
                cancel(row.task_id)
        thread.join(policy.stop_grace_seconds)
    if thread.is_alive():
        return _Attempt(None, timed_out=True, stopped=False)
    if attempt < policy.max_attempts:
        return _Attempt(None, timed_out=True)
    message = f"timed out after {limit:g} s on attempt {attempt}"
    return _Attempt(_timeout(row.task_id, attempt, message, limit), timed_out=True)


def queue_report(plan: Plan, store: QueueStore, run_id: str) -> RunReport:
    """Return the run's report in plan order; an entry still pending or claimed reads ``not-run``.

    A row marked ``outside`` or ``excluded`` gives its result that origin.
    """
    rows = {r.task_id: r for r in store.rows(run_id)}
    results: list[TaskResult] = []
    for entry in plan.entries:
        row = rows.get(entry.task_id)
        if row is not None and row.state in TERMINAL and row.result:
            result = TaskResult.from_dict(json.loads(row.result))
            if row.origin != QUEUE:
                result = replace(result, origin=row.origin)
        else:
            result = TaskResult(entry.task_id, NOT_RUN, "still queued")
        results.append(replace(result, period=entry.period.key) if entry.period else result)
    return RunReport(plan.fingerprint, dry_run=False, concurrency=1, results=tuple(results))


__all__ = [
    "ATTEMPTS_EXHAUSTED",
    "BLOCKED",
    "CLAIMED",
    "EXCLUDED",
    "EXIT_TASK_STILL_RUNNING",
    "FAILED",
    "LEASE_SECONDS",
    "MARKABLE",
    "OUTSIDE",
    "PENDING",
    "QUEUE",
    "SKIPPED",
    "SUCCEEDED",
    "SUSPECT",
    "SUSPECT_LOST",
    "SUSPECT_RECLAIMS",
    "TASK_TIMEOUT",
    "TERMINAL",
    "AttemptBudget",
    "MemoryQueueStore",
    "QueueConflictError",
    "QueueRow",
    "QueueStore",
    "TaskStillRunningError",
    "WorkerSummary",
    "default_worker_id",
    "freeze_plan",
    "lost_claim",
    "markable_changes",
    "queue_report",
    "run_worker",
    "settle_lost",
]
