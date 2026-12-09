"""Replay a recorded queue run under the queue's dispatch rules, with its outcomes and worker startup, and no hindsight.

:func:`observe` reads one run of the run log (:mod:`bricksmith.ops.runlog`): per task its outcome (``succeeded``,
``failed``, ``blocked``, ``skipped``), the span it took from its first start to its last finish (so retries count) and
the process that started it, and per worker process the offset of its first task start from the run's start (its
arrival). :func:`estimates` is what a launcher knows before the run: the median durations of the *other* runs of the
log (:func:`~bricksmith.runner.schedule.durations_from_runs`), never the simulated run's own.

:func:`simulate` replays a plan against an observation, event by event. Priorities are the queue's
(:func:`~bricksmith.runner.schedule.remaining_paths` over the estimates), so dispatch never reads a recorded duration;
a recorded span only decides when a started task ends, and its outcome is known only then. A run entry is ready when
every in-plan dependency succeeded or was skipped; a pending entry with a failed or blocked dependency is settled
``blocked`` at once and never runs. Among the ready entries of a worker class (``ops = {"worker_class": NAME}``,
default ``default``), :func:`~bricksmith.runner.schedule.pick` chooses, at most the class's arrived workers running and,
with ``max_weight``, within the weight limit (an entry heavier than the limit runs alone). Each class has a pool of
workers that arrive at their recorded offsets (a worker beyond the recorded ones at their median; ``startup`` replaces
them all) and live until the run ends, as a queue worker does. The result is the wall time, worker, startup, busy and
idle hours and cost per class, and the deviation from the recorded wall time.

With ``launcher`` (:class:`~bricksmith.runner.launcher.LauncherSettings`) the pools are elastic: no worker exists at
the start, and at every event moment (a task end, a worker arrival, a running task nearing or reaching its expected
end) :func:`~bricksmith.runner.launcher.decide` starts workers, which arrive after their class's
``startup_seconds``, and stops idle ones. Each worker then counts from its launch to its stop, and
:attr:`SimulationResult.peak_cost_per_hour` gives the highest cost per hour any moment reached.
:func:`measured_startup` gives each class's startup as the run recorded it.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from statistics import median
from typing import TYPE_CHECKING

from bricksmith.errors import ValidationError
from bricksmith.ops.runlog import BLOCKED, FAILED, RunLog
from bricksmith.runner.launcher import ALIVE, RUNNING, STARTING, Snapshot, WorkerState, decide
from bricksmith.runner.schedule import (
    DEFAULT_SECONDS,
    HISTORY_RUNS,
    durations_from_runs,
    pick,
    remaining_paths,
    weight_of,
)

if TYPE_CHECKING:
    from collections.abc import Mapping

    from bricksmith.ops.runlog import RunRecord, TaskRecord
    from bricksmith.plan.model import Plan, PlanEntry
    from bricksmith.runner.launcher import LauncherSettings

SUCCEEDED = "succeeded"
SKIPPED = "skipped"
PENDING = "pending"
_RUNNING = RUNNING
#: The outcomes a recorded task can carry into a simulation.
OUTCOMES = (SUCCEEDED, FAILED, BLOCKED, SKIPPED)
#: The worker class of a task that declares none.
DEFAULT_CLASS = "default"
#: The relative deviation from the recorded wall time within which a simulation reproduces its run.
TOLERANCE = 0.10
_HOUR = 3600.0


def _instant(text: str) -> float | None:
    """Return an ISO time as POSIX seconds, ``None`` when absent or unreadable."""
    if not text:
        return None
    try:
        return datetime.fromisoformat(text).timestamp()
    except ValueError:
        return None


@dataclass(frozen=True)
class RecordedTask:
    """One task as the run recorded it: its outcome, the seconds it held a worker and the process that started it."""

    task_id: str
    outcome: str
    seconds: float
    process: str = ""


@dataclass(frozen=True)
class Observation:
    """What a recorded run says: its tasks, each worker process's arrival offset and its wall seconds."""

    run_id: str
    plan_fingerprint: str
    tasks: Mapping[str, RecordedTask]
    workers: Mapping[str, float]
    wall_seconds: float | None

    @property
    def arrivals(self) -> tuple[float, ...]:
        """Every recorded worker's arrival offset, sorted."""
        return tuple(sorted(self.workers.values()))


def _span(task: TaskRecord) -> float:
    start, end = _instant(task.started), _instant(task.finished)
    if start is not None and end is not None and end >= start:
        return end - start
    seconds = task.seconds
    return float(seconds) if isinstance(seconds, int | float) and seconds >= 0 else 0.0


def observe(run: RunRecord) -> Observation:
    """Return what ``run`` recorded; a task still running or of an unknown state is left out (unrecorded)."""
    begin = _instant(run.started)
    tasks: dict[str, RecordedTask] = {}
    firsts: dict[str, float] = {}
    last_end: float | None = None
    for task in run.tasks.values():
        if task.state in OUTCOMES:
            spent = 0.0 if task.state in (BLOCKED, SKIPPED) else _span(task)
            tasks[task.task_id] = RecordedTask(task.task_id, task.state, spent, task.process)
        start, end = _instant(task.started), _instant(task.finished)
        if task.process and start is not None:
            firsts[task.process] = min(firsts.get(task.process, start), start)
        if end is not None:
            last_end = end if last_end is None else max(last_end, end)
    workers = {p: max(0.0, first - begin) for p, first in firsts.items()} if begin is not None else {}
    finish = _instant(run.finished) if run.finished else None
    finish = finish if finish is not None else last_end
    wall = finish - begin if begin is not None and finish is not None and finish >= begin else None
    return Observation(run.run_id, run.plan_fingerprint, tasks, workers, wall)


def estimates(log: RunLog, run_id: str, *, runs: int = HISTORY_RUNS) -> dict[str, float]:
    """Return the median durations a launcher would have had: the log's other runs, never ``run_id`` itself."""
    return durations_from_runs(RunLog([r for r in log.runs if r.run_id != run_id]), runs=runs)


def median_arrival(arrivals: tuple[float, ...]) -> float:
    """Return the median arrival offset, 0 when no worker was recorded."""
    return float(median(arrivals)) if arrivals else 0.0


def worker_class(entry: PlanEntry) -> str:
    """Return the entry's ``ops`` ``worker_class`` (default :data:`DEFAULT_CLASS`); it must be a non-empty string."""
    value = entry.ops.get("worker_class", DEFAULT_CLASS) if entry.ops else DEFAULT_CLASS
    if not isinstance(value, str) or not value.strip():
        msg = f"{entry.task_id}: ops worker_class must be a non-empty string, got {value!r}"
        raise ValidationError(msg)
    return value


@dataclass(frozen=True)
class Settings:
    """What the simulation may vary: workers per class, a startup for every worker, rates per class, a weight limit."""

    workers: Mapping[str, int] = field(default_factory=dict)
    startup: float | None = None
    rates: Mapping[str, float] = field(default_factory=dict)
    max_weight: int | None = None

    def __post_init__(self) -> None:
        """Refuse a count, startup, rate or weight limit out of range."""
        if any(n < 1 for n in self.workers.values()):
            msg = "a worker class needs at least 1 worker"
            raise ValidationError(msg)
        if self.startup is not None and self.startup < 0:
            msg = "startup must be at least 0 seconds"
            raise ValidationError(msg)
        if any(r < 0 for r in self.rates.values()):
            msg = "a rate per hour must be at least 0"
            raise ValidationError(msg)
        if self.max_weight is not None and self.max_weight < 1:
            msg = "max_weight must be at least 1"
            raise ValidationError(msg)


@dataclass(frozen=True)
class SimulatedTask:
    """One task in the simulation: when it started and ended, on which worker, and whether its span was recorded."""

    task_id: str
    worker_class: str
    outcome: str
    start: float
    end: float
    worker: int | None
    recorded: bool

    def to_dict(self) -> dict[str, object]:
        """Return the JSON form."""
        return {
            "end": self.end, "outcome": self.outcome, "recorded": self.recorded, "start": self.start,
            "task_id": self.task_id, "worker": self.worker, "worker_class": self.worker_class,
        }  # fmt: skip


@dataclass(frozen=True)
class SimulatedWorker:
    """One worker of the simulation: when it was launched, arrived and left (``left`` is the run's end when kept)."""

    worker_class: str
    index: int
    launched: float
    arrived: float
    left: float

    def to_dict(self) -> dict[str, object]:
        """Return the JSON form."""
        return {
            "arrived": self.arrived, "index": self.index, "launched": self.launched, "left": self.left,
            "worker_class": self.worker_class,
        }  # fmt: skip


@dataclass(frozen=True)
class ClassUsage:
    """One worker class's pool over the simulated run, in hours; ``cost`` is ``None`` without a rate."""

    worker_class: str
    workers: int
    worker_hours: float
    startup_hours: float
    busy_hours: float
    idle_hours: float
    rate: float | None
    cost: float | None

    def to_dict(self) -> dict[str, object]:
        """Return the JSON form."""
        return {
            "busy_hours": self.busy_hours, "cost": self.cost, "idle_hours": self.idle_hours, "rate": self.rate,
            "startup_hours": self.startup_hours, "worker_class": self.worker_class, "worker_hours": self.worker_hours,
            "workers": self.workers,
        }  # fmt: skip


@dataclass(frozen=True)
class SimulationResult:
    """A simulated run: its tasks, its classes, its wall time and how far it is from the recorded one."""

    run_id: str
    wall_seconds: float
    recorded_wall_seconds: float | None
    tasks: tuple[SimulatedTask, ...]
    classes: tuple[ClassUsage, ...]
    workers: tuple[SimulatedWorker, ...] = ()
    elastic: bool = False

    @property
    def peak_cost_per_hour(self) -> float | None:
        """The highest cost per hour of the launched workers at any moment, ``None`` when no class has a rate."""
        rates = {c.worker_class: c.rate for c in self.classes if c.rate is not None}
        if not rates:
            return None
        moments = {w.launched for w in self.workers}
        return max(
            (sum(rates.get(w.worker_class, 0.0) for w in self.workers if w.launched <= t < w.left) for t in moments),
            default=0.0,
        )

    @property
    def worker_hours(self) -> float:
        """Every class's worker hours."""
        return sum(c.worker_hours for c in self.classes)

    @property
    def idle_hours(self) -> float:
        """Every class's idle hours (startup excluded)."""
        return sum(c.idle_hours for c in self.classes)

    @property
    def cost(self) -> float | None:
        """The cost of the classes that have a rate, ``None`` when none has."""
        priced = [c.cost for c in self.classes if c.cost is not None]
        return sum(priced) if priced else None

    @property
    def deviation(self) -> float | None:
        """The simulated wall time's relative deviation from the recorded one, ``None`` without a recorded one."""
        if not self.recorded_wall_seconds:
            return None
        return (self.wall_seconds - self.recorded_wall_seconds) / self.recorded_wall_seconds

    @property
    def within_tolerance(self) -> bool:
        """Whether the deviation is within :data:`TOLERANCE`."""
        return self.deviation is not None and abs(self.deviation) <= TOLERANCE

    @property
    def unrecorded(self) -> tuple[str, ...]:
        """The tasks that ran on an estimate because the run recorded no span for them."""
        return tuple(t.task_id for t in self.tasks if not t.recorded and t.outcome in (SUCCEEDED, FAILED))

    def to_dict(self) -> dict[str, object]:
        """Return the JSON form."""
        return {
            "classes": [c.to_dict() for c in self.classes], "cost": self.cost, "deviation": self.deviation,
            "elastic": self.elastic, "idle_hours": self.idle_hours, "peak_cost_per_hour": self.peak_cost_per_hour,
            "recorded_wall_seconds": self.recorded_wall_seconds, "run_id": self.run_id,
            "tasks": [t.to_dict() for t in self.tasks], "tolerance": TOLERANCE, "unrecorded": list(self.unrecorded),
            "wall_seconds": self.wall_seconds, "within_tolerance": self.within_tolerance,
            "worker_hours": self.worker_hours, "workers": [w.to_dict() for w in self.workers],
        }  # fmt: skip


def measured_startup(plan: Plan, observed: Observation) -> dict[str, float]:
    """Return each worker class's startup as ``observed`` recorded it: the median arrival of its workers.

    A class whose tasks no recorded worker started takes the median arrival of every recorded worker (0 when none).
    """
    pools = _pools(plan.to_run, observed, Settings())
    everyone = median_arrival(observed.arrivals)
    classes = {e.task_id: worker_class(e) for e in plan.to_run}
    found: dict[str, float] = {}
    for name in pools:
        seen = {t.process for t in observed.tasks.values() if t.process and classes.get(t.task_id) == name}
        recorded = tuple(sorted(observed.workers[p] for p in seen if p in observed.workers))
        found[name] = median_arrival(recorded) if recorded else everyone
    return found


def _pools(entries: tuple[PlanEntry, ...], observed: Observation, settings: Settings) -> dict[str, list[float]]:
    """Return each class's worker arrival offsets, in worker order."""
    classes = {e.task_id: worker_class(e) for e in entries}
    everyone = observed.arrivals
    pools: dict[str, list[float]] = {}
    for name in sorted(set(classes.values())):
        seen = {t.process for t in observed.tasks.values() if t.process and classes.get(t.task_id) == name}
        recorded = sorted(observed.workers[p] for p in seen if p in observed.workers)
        count = settings.workers.get(name) or len(recorded) or 1
        extra = median_arrival(tuple(recorded) or everyone)
        arrivals = [recorded[i] if i < len(recorded) else extra for i in range(count)]
        pools[name] = [settings.startup] * count if settings.startup is not None else arrivals
    return pools


@dataclass
class _Run:
    """The mutable state of one simulation."""

    state: dict[str, str]
    start: dict[str, float] = field(default_factory=dict)
    end: dict[str, float] = field(default_factory=dict)
    worker: dict[str, int] = field(default_factory=dict)
    running: dict[str, float] = field(default_factory=dict)
    pools: dict[str, list[_Worker]] = field(default_factory=dict)


@dataclass
class _Worker:
    """One worker's life: launched, arrives, and leaves when stopped (``None`` while kept)."""

    launched: float
    arrives: float
    left: float | None = None

    def present(self) -> float:
        """Return the arrival when the worker is still kept, else infinity (it can never take work again)."""
        return self.arrives if self.left is None else float("inf")


def simulate(
    plan: Plan,
    observed: Observation,
    durations: Mapping[str, float],
    settings: Settings | None = None,
    *,
    launcher: LauncherSettings | None = None,
) -> SimulationResult:
    """Replay ``plan`` with ``observed``'s outcomes, spans and worker arrivals, its priorities from ``durations``.

    A run whose plan fingerprint is recorded and differs from ``plan``'s is refused: its outcomes belong to another
    graph. An entry the run did not record runs on its estimate (the median of the known ones, else
    :data:`~bricksmith.runner.schedule.DEFAULT_SECONDS`) and succeeds. With ``launcher`` the pools are elastic (see the
    module docstring); a ceiling that admits no worker while work is pending stalls the simulation and is refused.
    """
    options = settings or Settings()
    if observed.plan_fingerprint and observed.plan_fingerprint != plan.fingerprint:
        msg = f"run {observed.run_id} was recorded from another plan ({observed.plan_fingerprint[:12]})"
        raise ValidationError(msg)
    entries = plan.to_run
    ids = {e.task_id for e in entries}
    order = {e.task_id: i for i, e in enumerate(entries)}
    deps = {e.task_id: tuple(d for d in e.depends_on if d in ids) for e in entries}
    classes = {e.task_id: worker_class(e) for e in entries}
    priority = remaining_paths(entries, durations)
    known = [durations[t] for t in ids if t in durations]
    fallback = float(median(known)) if known else DEFAULT_SECONDS
    run = _Run(dict.fromkeys(ids, PENDING))
    if launcher is None:
        run.pools = {
            name: [_Worker(0.0, a) for a in arrivals] for name, arrivals in _pools(entries, observed, options).items()
        }
    else:
        run.pools = {name: [] for name in sorted(set(classes.values()))}
    now = 0.0
    while True:
        _settle(entries, observed, deps, run, now)
        for name, pool in run.pools.items():
            arrivals = [w.present() for w in pool]
            chosen = _dispatch(entries, name, arrivals, classes, deps, priority, order, run, now, options.max_weight)
            for task_id, worker in chosen:
                recorded = observed.tasks.get(task_id)
                spent = recorded.seconds if recorded and recorded.outcome in (SUCCEEDED, FAILED) else None
                run.state[task_id], run.worker[task_id], run.start[task_id] = _RUNNING, worker, now
                run.running[task_id] = now + (durations.get(task_id, fallback) if spent is None else spent)
        if launcher is not None and _launch(entries, classes, durations, run, now, launcher):
            continue
        pending = [t for t, s in run.state.items() if s == PENDING]
        if not pending and not run.running:
            break
        now = _next_moment(pending, classes, durations, fallback, run, now, launcher)
        _finish(observed, run, now)
    return _result(entries, observed, classes, run, options, launcher)


def _next_moment(  # noqa: PLR0913, PLR0917 - the run's state and what the next event may be
    pending: list[str],
    classes: Mapping[str, str],
    durations: Mapping[str, float],
    fallback: float,
    run: _Run,
    now: float,
    launcher: LauncherSettings | None,
) -> float:
    """Return the next event moment: a task end, an arrival ahead or, elastically, a task nearing its expected end."""
    waiting = set(run.pools) if launcher is not None else {classes[t] for t in pending}
    later = [w.arrives for name in waiting for w in run.pools[name] if w.left is None and w.arrives > now]
    moments = list(run.running.values()) + later
    if launcher is not None:
        moments += _nearing(classes, durations, fallback, run, now, launcher)
    if not moments:
        msg = "the simulation stalled: " + ", ".join(sorted(pending))
        if launcher is not None:
            msg += " (the ceiling admits no worker for them)"
        raise ValidationError(msg)
    return min(moments)


def _finish(observed: Observation, run: _Run, now: float) -> None:
    """End every running task whose span ends by ``now``, with its recorded outcome."""
    for task_id, ends in list(run.running.items()):
        if ends <= now:
            recorded = observed.tasks.get(task_id)
            run.state[task_id] = recorded.outcome if recorded and recorded.outcome == FAILED else SUCCEEDED
            run.end[task_id] = ends
            del run.running[task_id]


def _nearing(  # noqa: PLR0913, PLR0917 - the moments a hold may begin or expire
    classes: Mapping[str, str],
    durations: Mapping[str, float],
    fallback: float,
    run: _Run,
    now: float,
    launcher: LauncherSettings,
) -> list[float]:
    """Return when running tasks reach their expected end, and come within each class's startup of it."""
    startups = {launcher.policy(name).startup_seconds for name in set(classes.values())}
    found: list[float] = []
    for task_id in run.running:
        expected = run.start[task_id] + durations.get(task_id, fallback)
        found += [m for m in (expected, *(expected - s for s in startups)) if m > now]
    return found


def _launch(  # noqa: PLR0913, PLR0917 - one launcher cycle over the run's state
    entries: tuple[PlanEntry, ...],
    classes: Mapping[str, str],
    durations: Mapping[str, float],
    run: _Run,
    now: float,
    launcher: LauncherSettings,
) -> bool:
    """Apply one :func:`decide` cycle; return whether a started worker arrived at once (dispatch again)."""
    workers: list[WorkerState] = []
    serving = {(classes[t], run.worker[t]): t for t in run.running}
    for name, pool in run.pools.items():
        for i, worker in enumerate(pool):
            if worker.left is None:
                state = ALIVE if worker.arrives <= now else STARTING
                workers.append(WorkerState(f"{name}#{i}", name, state, serving.get((name, i), "")))
    states = dict(run.state.items())
    elapsed = {t: now - run.start[t] for t in run.running}
    cycle = decide(Snapshot(entries, states, tuple(workers), elapsed, durations, classes), launcher)
    for stop in cycle.stops:
        name, _, index = stop.worker_id.rpartition("#")
        run.pools[name][int(index)].left = now
    arrived = False
    for start in cycle.starts:
        startup = launcher.policy(start.worker_class).startup_seconds
        run.pools.setdefault(start.worker_class, []).append(_Worker(now, now + startup))
        arrived = arrived or startup <= 0
    return arrived


def _settle(
    entries: tuple[PlanEntry, ...],
    observed: Observation,
    deps: Mapping[str, tuple[str, ...]],
    run: _Run,
    now: float,
) -> None:
    """Settle blocked entries (a failed or blocked dependency) and ready entries the run recorded as skipped."""
    changed = True
    while changed:
        changed = False
        for entry in entries:
            task_id = entry.task_id
            if run.state[task_id] != PENDING:
                continue
            upstream = [run.state[d] for d in deps[task_id]]
            recorded = observed.tasks.get(task_id)
            if any(s in (FAILED, BLOCKED) for s in upstream):
                run.state[task_id] = BLOCKED
            elif recorded and recorded.outcome == SKIPPED and all(s in (SUCCEEDED, SKIPPED) for s in upstream):
                run.state[task_id] = SKIPPED
            else:
                continue
            run.start[task_id] = run.end[task_id] = now
            changed = True


def _dispatch(  # noqa: PLR0913, PLR0917 - one class's dispatch over the run's state
    entries: tuple[PlanEntry, ...],
    name: str,
    arrivals: list[float],
    classes: Mapping[str, str],
    deps: Mapping[str, tuple[str, ...]],
    priority: Mapping[str, float],
    order: Mapping[str, int],
    run: _Run,
    now: float,
    max_weight: int | None,
) -> list[tuple[str, int]]:
    """Return the ready entries of class ``name`` that :func:`pick` starts, each with the lowest idle arrived worker."""
    arrived = [i for i, at in enumerate(arrivals) if at <= now]
    busy = {run.worker[t] for t in run.running if classes[t] == name}
    idle = [i for i in arrived if i not in busy]
    if not idle:
        return []
    ready = [
        e
        for e in entries
        if classes[e.task_id] == name
        and run.state[e.task_id] == PENDING
        and all(run.state[d] in (SUCCEEDED, SKIPPED) for d in deps[e.task_id])
    ]
    held = [e for e in entries if e.task_id in run.running and classes[e.task_id] == name]
    weight = sum(weight_of(e) for e in held)
    chosen = pick(
        ready, running=len(held), running_weight=weight, limit=len(arrived), max_weight=max_weight,
        priority=priority, order=order,
    )  # fmt: skip
    return [(entry.task_id, worker) for entry, worker in zip(chosen, idle, strict=False)]


def _result(  # noqa: PLR0913, PLR0917 - the finished run and what it was simulated with
    entries: tuple[PlanEntry, ...],
    observed: Observation,
    classes: Mapping[str, str],
    run: _Run,
    options: Settings,
    launcher: LauncherSettings | None,
) -> SimulationResult:
    wall = max(run.end.values(), default=0.0)
    tasks = tuple(
        SimulatedTask(
            e.task_id, classes[e.task_id], run.state[e.task_id], run.start[e.task_id], run.end[e.task_id],
            run.worker.get(e.task_id), _recorded(observed, e.task_id),
        )
        for e in entries
    )  # fmt: skip
    usage: list[ClassUsage] = []
    lives: list[SimulatedWorker] = []
    for name, pool in run.pools.items():
        left = [wall if w.left is None else min(w.left, wall) for w in pool]
        lives += [
            SimulatedWorker(name, i, w.launched, w.arrives, end)
            for i, (w, end) in enumerate(zip(pool, left, strict=True))
        ]
        busy = sum(t.end - t.start for t in tasks if t.worker_class == name and t.worker is not None) / _HOUR
        worker_hours = sum(end - w.launched for w, end in zip(pool, left, strict=True)) / _HOUR
        startup = sum(min(w.arrives, end) - w.launched for w, end in zip(pool, left, strict=True)) / _HOUR
        rate = options.rates.get(name) if launcher is None else launcher.policy(name).rate_per_hour
        cost = worker_hours * rate if rate is not None else None
        idle = max(0.0, worker_hours - startup - busy)
        usage.append(ClassUsage(name, len(pool), worker_hours, startup, busy, idle, rate, cost))
    return SimulationResult(
        observed.run_id, wall, observed.wall_seconds, tasks, tuple(usage), tuple(lives), launcher is not None
    )


def _recorded(observed: Observation, task_id: str) -> bool:
    recorded = observed.tasks.get(task_id)
    return recorded is not None and recorded.outcome in (SUCCEEDED, FAILED, SKIPPED)


__all__ = [
    "DEFAULT_CLASS",
    "OUTCOMES",
    "TOLERANCE",
    "ClassUsage",
    "Observation",
    "RecordedTask",
    "Settings",
    "SimulatedTask",
    "SimulatedWorker",
    "SimulationResult",
    "estimates",
    "measured_startup",
    "median_arrival",
    "observe",
    "simulate",
    "worker_class",
]
