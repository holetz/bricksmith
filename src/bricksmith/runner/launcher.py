"""Decide how many queue workers each worker class needs, under a cost-per-hour ceiling, and act on a worker pool.

:func:`decide` looks at one :class:`Snapshot` of a queue run (each task's state, the seconds its claim has run, the
workers of every class and the expected seconds per task) and returns a :class:`Cycle`: the workers to start, to hold
and to stop, each with its reason, and the cost per hour before and after.

- **Start.** Per class, the backlog is the expected seconds of the ready tasks no idle or starting worker will take.
  One more worker starts only while backlog / (alive + starting + 1) exceeds the class's measured startup, never
  beyond the uncovered ready tasks nor the class's ``max_workers``. A ready task on the critical path (the largest
  remaining path among unfinished tasks) starts one even below that threshold when no worker serves the critical path.
- **Hold.** A pending task is imminent when every unfinished dependency is running, none has overrun its expected
  seconds and the latest is expected to end within the class's startup. Imminent tasks, soonest first, are covered
  by starting workers, then by busy workers expected to finish before them (a dependency's own worker ends just as the
  task becomes ready, on the estimate the hold doubts, so it is not counted), then by idle workers held for them.
  Holds are recomputed each cycle, so a hold expires as soon as a dependency overruns its estimate. Every other idle
  worker stops.
- **Ceiling.** The cost per hour is each class's ``rate_per_hour`` times its alive and starting workers. A start is
  admitted only within the ceiling (critical-path starts first, then the longest remaining path); above it, held
  workers stop too. A busy or starting worker is never stopped; a cycle still above the ceiling says so.

:func:`run_launcher` drives a :class:`WorkerPool` over a frozen queue (:mod:`bricksmith.runner.queue`): each cycle it
reads the rows (a claim's ``owner`` is a busy worker, the claim's first sighting dates its elapsed seconds), asks the
pool for its workers, decides, starts and stops through the pool, logs the cycle on the ``bricksmith.runner.launcher``
logger and, with ``events``, emits one ``launcher_cycle`` event; it returns once every row is terminal, stopping the
workers it still has. A worker counts as starting until it claims a task or its class's startup elapsed.
:class:`ThreadWorkerPool` runs each worker on a thread of this process, typically
:func:`~bricksmith.runner.queue.run_worker` with the given ``worker_id`` and :func:`stoppable_wait` as its ``wait``.

Expected seconds come from :func:`~bricksmith.runner.schedule.durations_from_runs`, which keeps every successful
record, quick ones included, so a quick task never inherits a long estimate.
"""

from __future__ import annotations

import logging
import threading
import time
import uuid
from dataclasses import dataclass, field
from statistics import median
from typing import TYPE_CHECKING, Protocol

from bricksmith.errors import ValidationError
from bricksmith.ops.events import LAUNCHER_CYCLE, events_of_run
from bricksmith.runner.queue import BLOCKED, CLAIMED, FAILED, PENDING, SKIPPED, SUCCEEDED, SUSPECT, TERMINAL
from bricksmith.runner.schedule import DEFAULT_SECONDS, remaining_paths

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from bricksmith.ops.events import EventSink, RunEvents
    from bricksmith.plan.model import Plan, PlanEntry
    from bricksmith.runner.queue import QueueRow, QueueStore

#: A worker submitted that has not yet arrived to claim work.
STARTING = "starting"
#: A worker that arrived: busy when it holds a claim, idle otherwise.
ALIVE = "alive"
#: The task state a simulation gives a running task (a queue says ``claimed``).
RUNNING = "running"
_DONE = (SUCCEEDED, SKIPPED)
_BAD = (FAILED, BLOCKED)
_RUNNING = (CLAIMED, RUNNING)
_WAITING = (PENDING, SUSPECT)
_EPSILON = 1e-9
_LOG = logging.getLogger("bricksmith.runner.launcher")


@dataclass(frozen=True)
class ClassPolicy:
    """One worker class: its measured startup in seconds, its cost per worker hour and its most workers.

    ``exclusive`` marks a class whose worker runs one task alone on a whole cluster
    (:class:`~bricksmith.runner.compute_class.MultiNodeClass`): :class:`LauncherSettings` refuses a ceiling below its
    rate, since not one of its workers could ever start.
    """

    startup_seconds: float = 0.0
    rate_per_hour: float = 0.0
    max_workers: int | None = None
    exclusive: bool = False

    def __post_init__(self) -> None:
        """Refuse a startup, rate or worker limit out of range."""
        if self.startup_seconds < 0 or self.rate_per_hour < 0:
            msg = "a worker class needs startup_seconds >= 0 and rate_per_hour >= 0"
            raise ValidationError(msg)
        if self.max_workers is not None and self.max_workers < 1:
            msg = "max_workers must be at least 1"
            raise ValidationError(msg)


@dataclass(frozen=True)
class LauncherSettings:
    """The cost-per-hour ceiling and each class's policy; a class not named takes ``default``."""

    ceiling_per_hour: float
    classes: Mapping[str, ClassPolicy] = field(default_factory=dict)
    default: ClassPolicy = ClassPolicy()

    def __post_init__(self) -> None:
        """Refuse a negative ceiling, or one below the cost per hour of one worker of an exclusive class."""
        if self.ceiling_per_hour < 0:
            msg = "the ceiling per hour must be at least 0"
            raise ValidationError(msg)
        for name, policy in sorted(self.classes.items()):
            if policy.exclusive and policy.rate_per_hour > self.ceiling_per_hour + _EPSILON:
                msg = (
                    f"the ceiling {self.ceiling_per_hour:.2f}/h is below the cost of one worker of the exclusive "
                    f"class {name} ({policy.rate_per_hour:.2f}/h): raise the ceiling or shrink the class"
                )
                raise ValidationError(msg)

    def policy(self, worker_class: str) -> ClassPolicy:
        """Return the policy of ``worker_class``."""
        return self.classes.get(worker_class, self.default)


@dataclass(frozen=True)
class WorkerState:
    """One worker as the launcher sees it: its class, ``starting`` or ``alive``, and the task it runs, if any."""

    worker_id: str
    worker_class: str
    state: str
    task_id: str = ""

    def __post_init__(self) -> None:
        """Refuse an unknown state."""
        if self.state not in (STARTING, ALIVE):
            msg = f"worker {self.worker_id}: state must be {STARTING} or {ALIVE}, got {self.state!r}"
            raise ValidationError(msg)


@dataclass(frozen=True)
class Snapshot:
    """One moment of a queue run, as :func:`decide` reads it.

    ``classes`` gives each task's worker class (default ``default``), ``states`` each task's state (a missing task is
    pending), ``elapsed`` the seconds each running task has run and ``durations`` the expected seconds per task.
    """

    entries: tuple[PlanEntry, ...]
    states: Mapping[str, str]
    workers: tuple[WorkerState, ...] = ()
    elapsed: Mapping[str, float] = field(default_factory=dict)
    durations: Mapping[str, float] = field(default_factory=dict)
    classes: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class Start:
    """Start one worker of ``worker_class``, for ``task_id``."""

    worker_class: str
    task_id: str
    reason: str

    def to_dict(self) -> dict[str, object]:
        """Return the JSON form."""
        return {"reason": self.reason, "task_id": self.task_id, "worker_class": self.worker_class}


@dataclass(frozen=True)
class Hold:
    """Keep the idle ``worker_id`` for ``task_id``, expected ready in ``seconds``."""

    worker_id: str
    task_id: str
    seconds: float
    reason: str

    def to_dict(self) -> dict[str, object]:
        """Return the JSON form."""
        return {"reason": self.reason, "seconds": self.seconds, "task_id": self.task_id, "worker_id": self.worker_id}


@dataclass(frozen=True)
class Stop:
    """Stop the idle ``worker_id``."""

    worker_id: str
    reason: str

    def to_dict(self) -> dict[str, object]:
        """Return the JSON form."""
        return {"reason": self.reason, "worker_id": self.worker_id}


@dataclass(frozen=True)
class Cycle:
    """One decision: what starts, is held and stops, and the cost per hour before and after against the ceiling."""

    starts: tuple[Start, ...]
    holds: tuple[Hold, ...]
    stops: tuple[Stop, ...]
    cost_before: float
    cost_after: float
    ceiling: float
    skipped: tuple[Start, ...] = ()

    @property
    def over_ceiling(self) -> bool:
        """Whether the cost per hour stays above the ceiling (only busy or starting workers keep it there)."""
        return self.cost_after > self.ceiling + _EPSILON

    def summary(self) -> str:
        """Return one line: the counts, the cost and every reason."""
        parts = [f"start {len(self.starts)}", f"hold {len(self.holds)}", f"stop {len(self.stops)}"]
        parts.append(f"cost/h {self.cost_before:.2f} -> {self.cost_after:.2f} (ceiling {self.ceiling:.2f})")
        reasons = [f"start {s.worker_class}: {s.reason}" for s in self.starts]
        reasons += [f"hold {h.worker_id}: {h.reason}" for h in self.holds]
        reasons += [f"stop {s.worker_id}: {s.reason}" for s in self.stops]
        reasons += [f"not started {s.worker_class}: ceiling ({s.reason})" for s in self.skipped]
        if self.over_ceiling:
            reasons.append("over the ceiling: only busy or starting workers remain above it")
        return "; ".join(parts + reasons)

    def to_dict(self) -> dict[str, object]:
        """Return the JSON form."""
        return {
            "ceiling": self.ceiling, "cost_after": self.cost_after, "cost_before": self.cost_before,
            "holds": [h.to_dict() for h in self.holds], "over_ceiling": self.over_ceiling,
            "skipped": [s.to_dict() for s in self.skipped], "starts": [s.to_dict() for s in self.starts],
            "stops": [s.to_dict() for s in self.stops],
        }  # fmt: skip


@dataclass(frozen=True)
class _Candidate:
    start: Start
    critical: bool
    path: float


@dataclass
class _Graph:
    """What every class's decision shares: dependencies, expectations, remaining paths and the critical path."""

    snapshot: Snapshot
    deps: dict[str, tuple[str, ...]]
    expected: dict[str, float]
    paths: dict[str, float]
    order: dict[str, int]
    critical: float

    @classmethod
    def of(cls, snapshot: Snapshot) -> _Graph:
        entries = snapshot.entries
        ids = {e.task_id for e in entries}
        known = [snapshot.durations[t] for t in ids if t in snapshot.durations]
        fallback = float(median(known)) if known else DEFAULT_SECONDS
        expected = {t: float(snapshot.durations.get(t, fallback)) for t in ids}
        paths = remaining_paths(entries, expected)
        unfinished = [t for t in ids if snapshot.states.get(t, PENDING) in _WAITING + _RUNNING]
        return cls(
            snapshot,
            {e.task_id: tuple(d for d in e.depends_on if d in ids) for e in entries},
            expected,
            paths,
            {e.task_id: i for i, e in enumerate(entries)},
            max((paths[t] for t in unfinished), default=0.0),
        )

    def state(self, task_id: str) -> str:
        return self.snapshot.states.get(task_id, PENDING)

    def worker_class(self, task_id: str) -> str:
        return self.snapshot.classes.get(task_id, "default")

    def remaining(self, task_id: str) -> float:
        return max(0.0, self.expected[task_id] - self.snapshot.elapsed.get(task_id, 0.0))

    def overrun(self, task_id: str) -> bool:
        return self.snapshot.elapsed.get(task_id, 0.0) > self.expected[task_id] + _EPSILON

    def ready(self, name: str) -> list[str]:
        """Return the class's pending tasks whose dependencies all succeeded or were skipped, best first."""
        found = [
            t for t in self.order
            if self.worker_class(t) == name and self.state(t) in _WAITING
            and all(self.state(d) in _DONE for d in self.deps[t])
        ]  # fmt: skip
        return sorted(found, key=lambda t: (-self.paths[t], self.order[t]))

    def imminent(self, name: str, horizon: float) -> tuple[list[tuple[float, str]], list[str]]:
        """Return the class's imminent tasks as ``(seconds until ready, task)``, soonest first, and the overrun ones."""
        soon: list[tuple[float, str]] = []
        overran: list[str] = []
        for task_id in self.order:
            if self.worker_class(task_id) != name or self.state(task_id) not in _WAITING:
                continue
            upstream = [d for d in self.deps[task_id] if self.state(d) not in _DONE]
            if not upstream or any(self.state(d) not in _RUNNING for d in upstream):
                continue
            late = [d for d in upstream if self.overrun(d)]
            if late:
                overran.append(late[0])
                continue
            eta = max(self.remaining(d) for d in upstream)
            if eta <= horizon + _EPSILON:
                soon.append((eta, task_id))
        return sorted(soon, key=lambda s: (s[0], self.order[s[1]])), overran


def _cost(settings: LauncherSettings, workers: tuple[WorkerState, ...], gone: set[str]) -> float:
    return sum(settings.policy(w.worker_class).rate_per_hour for w in workers if w.worker_id not in gone)


def decide(snapshot: Snapshot, settings: LauncherSettings) -> Cycle:
    """Return the workers to start, hold and stop for ``snapshot`` under ``settings``; see the module docstring."""
    graph = _Graph.of(snapshot)
    names = sorted(
        {graph.worker_class(e.task_id) for e in snapshot.entries} | {w.worker_class for w in snapshot.workers}
    )
    candidates: list[_Candidate] = []
    holds: list[Hold] = []
    stops: list[Stop] = []
    for name in names:
        policy = settings.policy(name)
        mine = [w for w in snapshot.workers if w.worker_class == name]
        idle = sorted((w for w in mine if w.state == ALIVE and not w.task_id), key=lambda w: w.worker_id)
        starting = [w for w in mine if w.state == STARTING]
        busy = [w for w in mine if w.state == ALIVE and w.task_id]
        ready = graph.ready(name)
        candidates += _starts(graph, name, policy, ready, len(idle) + len(starting), len(mine))
        spare = idle[len(ready) :]
        free = len(starting) - max(0, len(ready) - len(idle))
        held, rest = _holds(graph, name, policy, spare, max(0, free), busy)
        holds += held
        stops += rest
    gone = {s.worker_id for s in stops}
    before = _cost(settings, snapshot.workers, set())
    cost = _cost(settings, snapshot.workers, gone)
    while cost > settings.ceiling_per_hour + _EPSILON and holds:
        hold = holds.pop()
        stops.append(Stop(hold.worker_id, f"ceiling: released the hold for {hold.task_id}"))
        gone.add(hold.worker_id)
        cost = _cost(settings, snapshot.workers, gone)
    starts: list[Start] = []
    skipped: list[Start] = []
    for candidate in sorted(candidates, key=lambda c: (not c.critical, -c.path)):
        rate = settings.policy(candidate.start.worker_class).rate_per_hour
        if cost + rate <= settings.ceiling_per_hour + _EPSILON:
            starts.append(candidate.start)
            cost += rate
        else:
            skipped.append(candidate.start)
    return Cycle(tuple(starts), tuple(holds), tuple(stops), before, cost, settings.ceiling_per_hour, tuple(skipped))


def _starts(  # noqa: PLR0913, PLR0917 - one class's start decision over the shared graph
    graph: _Graph, name: str, policy: ClassPolicy, ready: list[str], covered: int, workers: int
) -> list[_Candidate]:
    """Return the class's candidate starts: the backlog rule, then the critical-path bypass."""
    uncovered = ready[covered:]
    served = any(graph.paths[t] >= graph.critical - _EPSILON for t in ready[:covered]) or any(
        graph.paths[t] >= graph.critical - _EPSILON for t in graph.order if graph.state(t) in _RUNNING
    )
    room = len(uncovered) if policy.max_workers is None else min(len(uncovered), policy.max_workers - workers)
    backlog = sum(graph.expected[t] for t in uncovered)
    found: list[_Candidate] = []
    for task_id in uncovered[: max(0, room)]:
        critical = graph.paths[task_id] >= graph.critical - _EPSILON
        if backlog / (workers + len(found) + 1) > policy.startup_seconds:
            share = backlog / (workers + len(found) + 1)
            reason = f"backlog: {share:.0f}s of work per worker > startup {policy.startup_seconds:.0f}s"
        elif critical and not found and not served:
            reason = f"critical path: {task_id} ({graph.paths[task_id]:.0f}s remaining)"
        else:
            break
        found.append(_Candidate(Start(name, task_id, reason), critical, graph.paths[task_id]))
    return found


def _holds(  # noqa: PLR0913, PLR0917 - one class's hold decision over the shared graph
    graph: _Graph, name: str, policy: ClassPolicy, spare: list[WorkerState], starting: int, busy: list[WorkerState]
) -> tuple[list[Hold], list[Stop]]:
    """Hold the spare idle workers imminent tasks need beyond starting and soon-free workers; stop the rest."""
    soon, overran = graph.imminent(name, policy.startup_seconds)
    freeing = sorted(graph.remaining(w.task_id) for w in busy)
    holds: list[Hold] = []
    for eta, task_id in soon:
        if starting:
            starting -= 1
            continue
        if freeing and freeing[0] < eta - _EPSILON:
            freeing.pop(0)
            continue
        if len(holds) == len(spare):
            break
        worker = spare[len(holds)]
        holds.append(Hold(worker.worker_id, task_id, eta, f"imminent {task_id}: ready in {eta:.0f}s"))
    why = f"hold expired: {overran[0]} overran its estimate" if overran else "no ready or imminent work"
    return holds, [Stop(w.worker_id, why) for w in spare[len(holds) :]]


@dataclass(frozen=True)
class PoolWorker:
    """One worker a pool still runs: its id, its class and when it was launched (the launcher's clock)."""

    worker_id: str
    worker_class: str
    launched: float


class WorkerPool(Protocol):
    """What the launcher needs from the place workers run."""

    def workers(self) -> list[PoolWorker]:
        """Return the workers still running."""
        ...

    def start(self, worker_class: str) -> str:
        """Start one worker of ``worker_class`` and return its id (the queue ``owner`` of its claims)."""
        ...

    def stop(self, worker_id: str) -> None:
        """Ask the idle worker ``worker_id`` to stop."""
        ...


class WorkerStoppedError(Exception):
    """Raised inside a pool worker when the launcher stopped it; the pool treats it as a normal end."""


def stoppable_wait(stopped: threading.Event) -> Callable[[float], None]:
    """Return a :func:`~bricksmith.runner.queue.run_worker` ``wait`` that ends the worker once ``stopped`` is set."""

    def wait(seconds: float) -> None:
        if stopped.wait(seconds):
            raise WorkerStoppedError

    return wait


class ThreadWorkerPool:
    """A :class:`WorkerPool` of threads in this process, each running ``work(worker_id, stopped)``.

    With ``with_class`` the body is called ``work(worker_id, stopped, worker_class)``, so it can pass the class on to
    :func:`~bricksmith.runner.queue.run_worker` and the worker claims only its class's tasks.
    """

    def __init__(
        self,
        work: Callable[..., object],
        *,
        clock: Callable[[], float] = time.time,
        with_class: bool = False,
    ) -> None:
        """Bind the worker body, the clock launch times are read on and whether the body receives the class."""
        self._work = work
        self._clock = clock
        self._with_class = with_class
        self._lock = threading.Lock()
        self._running: dict[str, tuple[PoolWorker, threading.Thread, threading.Event]] = {}
        self.errors: list[BaseException] = []

    def workers(self) -> list[PoolWorker]:
        """Return the workers whose thread is still alive."""
        with self._lock:
            return [w for w, thread, _ in self._running.values() if thread.is_alive()]

    def start(self, worker_class: str) -> str:
        """Start one worker thread."""
        worker_id = f"{worker_class}-{uuid.uuid4().hex[:8]}"
        stopped = threading.Event()
        thread = threading.Thread(
            target=self._run, args=(worker_id, worker_class, stopped), name=worker_id, daemon=True
        )
        with self._lock:
            self._running[worker_id] = (PoolWorker(worker_id, worker_class, self._clock()), thread, stopped)
        thread.start()
        return worker_id

    def stop(self, worker_id: str) -> None:
        """Set the worker's stop event."""
        with self._lock:
            found = self._running.get(worker_id)
        if found is not None:
            found[2].set()

    def join(self, timeout: float | None = None) -> None:
        """Wait for every worker thread to end."""
        with self._lock:
            threads = [thread for _, thread, _ in self._running.values()]
        for thread in threads:
            thread.join(timeout)

    def _run(self, worker_id: str, worker_class: str, stopped: threading.Event) -> None:
        try:
            if self._with_class:
                self._work(worker_id, stopped, worker_class)
            else:
                self._work(worker_id, stopped)
        except WorkerStoppedError:
            return
        except BaseException as error:  # noqa: BLE001 - kept for the caller, a worker thread must not die silently
            self.errors.append(error)


@dataclass(frozen=True)
class LauncherReport:
    """What a launcher run did: its cycles, and every worker it started and stopped."""

    cycles: int
    started: tuple[str, ...]
    stopped: tuple[str, ...]
    last: Cycle | None = None


@dataclass
class _Sightings:
    """What the loop remembers between cycles: when each claim was first seen, and which workers ever claimed."""

    claims: dict[tuple[str, str], float] = field(default_factory=dict)
    claimed: set[str] = field(default_factory=set)

    def elapsed(self, rows: list[QueueRow], now: float) -> dict[str, float]:
        found: dict[str, float] = {}
        for row in rows:
            if row.state == CLAIMED:
                first = self.claims.setdefault((row.task_id, row.token), now)
                found[row.task_id] = now - first
                self.claimed.add(row.owner)
        return found


def _snapshot(  # noqa: PLR0913, PLR0917 - one cycle's reading of the queue and the pool
    plan: Plan,
    rows: list[QueueRow],
    pool: list[PoolWorker],
    seen: _Sightings,
    now: float,
    settings: LauncherSettings,
    durations: Mapping[str, float],
) -> Snapshot:
    from bricksmith.runner.simulate import worker_class  # noqa: PLC0415 - simulate imports this module

    elapsed = seen.elapsed(rows, now)
    serving = {r.owner: r.task_id for r in rows if r.state == CLAIMED}
    workers = tuple(
        WorkerState(
            w.worker_id,
            w.worker_class,
            ALIVE
            if w.worker_id in seen.claimed or now - w.launched >= settings.policy(w.worker_class).startup_seconds
            else STARTING,
            serving.get(w.worker_id, ""),
        )
        for w in pool
    )
    entries = plan.to_run
    classes = {e.task_id: worker_class(e) for e in entries}
    return Snapshot(entries, {r.task_id: r.state for r in rows}, workers, elapsed, durations, classes)


def run_launcher(  # noqa: PLR0913 - the run, its pool and how the loop paces itself
    plan: Plan,
    store: QueueStore,
    pool: WorkerPool,
    *,
    run_id: str,
    settings: LauncherSettings,
    durations: Mapping[str, float],
    poll_seconds: float = 5.0,
    clock: Callable[[], float] = time.time,
    wait: Callable[[float], None] = time.sleep,
    events: EventSink | RunEvents | None = None,
) -> LauncherReport:
    """Start, hold and stop ``pool``'s workers for the frozen run ``run_id`` until every row is terminal.

    ``durations`` are the expected seconds per task (:func:`~bricksmith.runner.schedule.durations_from_runs`). The
    queue must already be frozen (:func:`~bricksmith.runner.queue.freeze_plan`); an empty queue is refused.
    With ``events`` (a sink, or a :class:`~bricksmith.ops.events.RunEvents` made for this run and plan) each cycle is
    one ``launcher_cycle`` event, numbered from 1 in its ``cycle`` field.
    """
    if poll_seconds < 0:
        msg = "poll_seconds must be at least 0"
        raise ValidationError(msg)
    stream = events_of_run(events, plan.fingerprint, run_id=run_id)
    seen = _Sightings()
    started: list[str] = []
    stopped: list[str] = []
    cycles = 0
    last: Cycle | None = None
    while True:
        rows = store.rows(run_id)
        if not rows:
            msg = f"run {run_id} has no queue rows: freeze the plan before launching workers"
            raise ValidationError(msg)
        workers = pool.workers()
        if all(r.state in TERMINAL for r in rows):
            for worker in workers:
                pool.stop(worker.worker_id)
                stopped.append(worker.worker_id)
            _LOG.info("launcher %s: every task is terminal; stopped %d worker(s)", run_id, len(workers))
            return LauncherReport(cycles, tuple(started), tuple(stopped), last)
        now = clock()
        last = decide(_snapshot(plan, rows, workers, seen, now, settings, durations), settings)
        cycles += 1
        for stop in last.stops:
            pool.stop(stop.worker_id)
            stopped.append(stop.worker_id)
        started += [pool.start(start.worker_class) for start in last.starts]
        _LOG.info("launcher %s cycle %d: %s", run_id, cycles, last.summary())
        if stream is not None:
            stream.emit(LAUNCHER_CYCLE, fields={**last.to_dict(), "cycle": cycles})
        wait(poll_seconds)


__all__ = [
    "ALIVE",
    "RUNNING",
    "STARTING",
    "ClassPolicy",
    "Cycle",
    "Hold",
    "LauncherReport",
    "LauncherSettings",
    "PoolWorker",
    "Snapshot",
    "Start",
    "Stop",
    "ThreadWorkerPool",
    "WorkerPool",
    "WorkerState",
    "WorkerStoppedError",
    "decide",
    "run_launcher",
    "stoppable_wait",
]
