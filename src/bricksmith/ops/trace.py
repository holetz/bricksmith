"""A neutral execution trace: what was planned and what happened, per task, from any executor.

The format is plain JSON so a project's own queue, a Databricks job or bricksmith's runner can all feed the same
plan-versus-actual timeline::

    {"run_id": "r1", "source": "bricksmith run log", "started": "2026-01-01T00:00:00+00:00",
     "tasks": [{"id": "extract", "lane": "ingest", "depends_on": [], "planned_start": 0, "planned_seconds": 60,
                "actual_start": 2, "actual_end": 70, "state": "succeeded", "attempts": 1, "error": ""}]}

Offsets are seconds from the run start (``started``, ISO 8601), so lanes from different clocks line up; ``actual_*`` is
``null`` for a task that has not started or finished. :func:`load_trace` validates a file, :meth:`Trace.from_run`
derives a trace from a run-log run (planned starts scheduled from dependencies and expected durations),
:func:`critical_path` returns the longest planned chain and :func:`progress` counts the run's tasks.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from bricksmith.errors import ValidationError

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

    from bricksmith.ops.runlog import RunRecord, TaskRecord

#: The states a trace task may carry.
STATES = ("pending", "running", "succeeded", "failed", "blocked", "skipped", "not-run")
DONE = frozenset({"succeeded", "failed", "blocked", "skipped", "not-run"})
#: The states of a task that did its work, and the state of one the plan leaves out.
RAN = frozenset({"succeeded", "failed"})
SKIPPED = "skipped"
#: The expected duration of a task nobody has measured yet.
DEFAULT_SECONDS = 60.0


def _number(value: object, what: str, *, optional: bool = True) -> float | None:
    if value is None and optional:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
        msg = f"trace: {what} must be a number of seconds, zero or more, got {value!r}"
        raise ValidationError(msg)
    return float(value)


@dataclass(frozen=True)
class TraceTask:
    """One task of a trace: its lane and dependencies, its planned interval and what actually happened."""

    id: str
    lane: str = ""
    depends_on: tuple[str, ...] = ()
    planned_start: float = 0.0
    planned_seconds: float = DEFAULT_SECONDS
    actual_start: float | None = None
    actual_end: float | None = None
    state: str = "pending"
    attempts: int = 0
    error: str = ""

    def __post_init__(self) -> None:
        """Refuse an unknown state, a negative interval and an end before the start."""
        if not self.id:
            msg = "trace: every task needs an id"
            raise ValidationError(msg)
        if self.state not in STATES:
            msg = f"trace: task {self.id} state must be one of {', '.join(STATES)}, not {self.state!r}"
            raise ValidationError(msg)
        _number(self.planned_start, f"task {self.id} planned_start", optional=False)
        _number(self.planned_seconds, f"task {self.id} planned_seconds", optional=False)
        _number(self.actual_start, f"task {self.id} actual_start")
        _number(self.actual_end, f"task {self.id} actual_end")
        if self.actual_start is not None and self.actual_end is not None and self.actual_end < self.actual_start:
            msg = f"trace: task {self.id} ends before it starts"
            raise ValidationError(msg)

    @property
    def planned_end(self) -> float:
        """Where the plan expected the task to end."""
        return self.planned_start + self.planned_seconds

    @property
    def late(self) -> float | None:
        """How many seconds after its planned start the task started (negative: early), when it started."""
        return None if self.actual_start is None else self.actual_start - self.planned_start

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> TraceTask:
        """Read one task, validating every field."""
        if not isinstance(data, dict):
            msg = "trace: every task must be an object"
            raise ValidationError(msg)
        depends = data.get("depends_on") or []
        if not isinstance(depends, list) or not all(isinstance(d, str) for d in depends):
            msg = f"trace: task {data.get('id')!r} depends_on must be a list of task ids"
            raise ValidationError(msg)
        attempts = data.get("attempts") or 0
        if isinstance(attempts, bool) or not isinstance(attempts, int) or attempts < 0:
            msg = f"trace: task {data.get('id')!r} attempts must be a whole number"
            raise ValidationError(msg)
        return cls(
            id=str(data.get("id") or ""),
            lane=str(data.get("lane") or ""),
            depends_on=tuple(depends),
            planned_start=_number(data.get("planned_start", 0), "planned_start", optional=False) or 0.0,
            planned_seconds=_number(data.get("planned_seconds", DEFAULT_SECONDS), "planned_seconds", optional=False)
            or 0.0,
            actual_start=_number(data.get("actual_start"), "actual_start"),
            actual_end=_number(data.get("actual_end"), "actual_end"),
            state=str(data.get("state") or "pending"),
            attempts=attempts,
            error=str(data.get("error") or ""),
        )

    def to_dict(self) -> dict[str, Any]:
        """Return the task in the trace format."""
        return {
            "id": self.id, "lane": self.lane, "depends_on": list(self.depends_on),
            "planned_start": self.planned_start, "planned_seconds": self.planned_seconds,
            "actual_start": self.actual_start, "actual_end": self.actual_end, "state": self.state,
            "attempts": self.attempts, "error": self.error,
        }  # fmt: skip


@dataclass(frozen=True)
class Trace:
    """A run's tasks with their planned and actual intervals."""

    run_id: str
    tasks: tuple[TraceTask, ...]
    started: str = ""
    source: str = ""
    state: str = ""

    def __post_init__(self) -> None:
        """Refuse repeated ids and dependencies on tasks the trace does not hold."""
        ids = [t.id for t in self.tasks]
        if len(ids) != len(set(ids)):
            repeated = sorted({i for i in ids if ids.count(i) > 1})
            msg = f"trace {self.run_id}: repeated task ids: {', '.join(repeated)}"
            raise ValidationError(msg)
        for task in self.tasks:
            unknown = [d for d in task.depends_on if d not in ids]
            if unknown:
                msg = f"trace {self.run_id}: task {task.id} depends on unknown {', '.join(unknown)}"
                raise ValidationError(msg)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Trace:
        """Read a trace, validating it."""
        if not isinstance(data, dict) or not isinstance(data.get("tasks"), list):
            msg = "trace: a trace is an object with a tasks list"
            raise ValidationError(msg)
        run_id = str(data.get("run_id") or "")
        if not run_id:
            msg = "trace: run_id is required"
            raise ValidationError(msg)
        return cls(
            run_id=run_id, tasks=tuple(TraceTask.from_dict(t) for t in data["tasks"]),
            started=str(data.get("started") or ""), source=str(data.get("source") or ""),
            state=str(data.get("state") or ""),
        )  # fmt: skip

    def to_dict(self) -> dict[str, Any]:
        """Return the trace in its JSON format."""
        return {
            "run_id": self.run_id, "source": self.source, "started": self.started, "state": self.state,
            "tasks": [t.to_dict() for t in self.tasks],
        }  # fmt: skip

    def get(self, task_id: str) -> TraceTask | None:
        """Return the task ``task_id``, or ``None``."""
        return next((t for t in self.tasks if t.id == task_id), None)

    @classmethod
    def from_run(
        cls,
        run: RunRecord,
        expected: Mapping[str, float] | None = None,
        depends_on: Mapping[str, Iterable[str]] | None = None,
    ) -> Trace:
        """Derive a trace from a run-log run.

        ``expected`` gives each task's expected seconds (missing: the measured duration of a task that ran, else
        :data:`DEFAULT_SECONDS`; a skipped task takes none); ``depends_on`` gives the plan's edges (missing: the
        ``blocked_by`` the log recorded). Planned starts are the earliest the dependencies allow; actual offsets are
        measured from the run's start.
        """
        expected, depends_on = expected or {}, depends_on or {}
        origin = _instant(run.started)
        edges = {
            tid: tuple(d for d in depends_on.get(tid, task.blocked_by) if d in run.tasks)
            for tid, task in run.tasks.items()
        }
        durations = {tid: _planned(task, expected.get(tid)) for tid, task in run.tasks.items()}
        starts = _schedule(edges, durations)

        def offset(when: str) -> float | None:
            moment = _instant(when)
            return None if moment is None or origin is None else max(0.0, (moment - origin).total_seconds())

        tasks = tuple(
            TraceTask(
                id=tid,
                lane=task.targets[0].rsplit(".", 1)[0] if task.targets else "",
                depends_on=edges[tid],
                planned_start=starts[tid],
                planned_seconds=durations[tid],
                actual_start=offset(task.started),
                actual_end=offset(task.finished) if task.state in DONE and task.started else None,
                state=task.state if task.state in STATES else "pending",
                attempts=task.attempts,
                error=(task.error or {}).get("message", ""),
            )
            for tid, task in run.tasks.items()
        )
        return cls(run.run_id, tasks, started=run.started, source="bricksmith run log", state=run.state)


def _planned(task: TaskRecord, expected: float | None) -> float:
    """Return the planned seconds of a logged task; the zero the log gives a task that never ran measures nothing."""
    if task.state == SKIPPED:
        return 0.0
    if expected is not None:
        return float(expected)
    return float(task.seconds) if task.state in RAN and task.seconds is not None else DEFAULT_SECONDS


def _instant(when: str) -> datetime | None:
    try:
        return datetime.fromisoformat(when) if when else None
    except ValueError:
        return None


def _order(edges: Mapping[str, Iterable[str]]) -> list[str]:
    """Return the tasks in dependency order; refuse a cycle."""
    order: list[str] = []
    state: dict[str, int] = {}

    def visit(node: str, path: tuple[str, ...]) -> None:
        if state.get(node) == 2:  # noqa: PLR2004 - visited
            return
        if state.get(node) == 1:
            msg = f"trace: dependency cycle through {' -> '.join((*path, node))}"
            raise ValidationError(msg)
        state[node] = 1
        for up in edges.get(node, ()):
            visit(up, (*path, node))
        state[node] = 2
        order.append(node)

    for node in edges:
        visit(node, ())
    return order


def _schedule(edges: Mapping[str, Iterable[str]], durations: Mapping[str, float]) -> dict[str, float]:
    starts: dict[str, float] = {}
    for node in _order(edges):
        starts[node] = max((starts[u] + durations[u] for u in edges.get(node, ())), default=0.0)
    return starts


def critical_path(trace: Trace) -> list[str]:
    """Return the longest chain of planned work (by planned end), from its first task to its last.

    A skipped task does no work: it takes no time and is left out of the chain.
    """
    edges = {t.id: t.depends_on for t in trace.tasks}
    seconds = {t.id: 0.0 if t.state == SKIPPED else t.planned_seconds for t in trace.tasks}
    if all(t.state == SKIPPED for t in trace.tasks):
        return []
    finish: dict[str, float] = {}
    before: dict[str, str | None] = {}
    for node in _order(edges):
        ups = edges[node]
        best = max(ups, key=lambda u: (finish[u], u), default=None)
        before[node] = best
        finish[node] = (finish[best] if best is not None else 0.0) + seconds[node]
    last: str | None = max(finish, key=lambda n: (finish[n], n))
    chain: list[str] = []
    while last is not None:
        chain.append(last)
        last = before[last]
    skipped = {t.id for t in trace.tasks if t.state == SKIPPED}
    return [tid for tid in reversed(chain) if tid not in skipped]


def progress(trace: Trace) -> dict[str, int]:
    """Return ``total``, ``done`` (finished in any way) and the count of every state but ``succeeded``."""
    states = [t.state for t in trace.tasks]
    return {
        "total": len(states), "done": sum(s in DONE for s in states), "failed": states.count("failed"),
        "blocked": states.count("blocked"), "running": states.count("running"), "pending": states.count("pending"),
        "skipped": states.count("skipped"), "not-run": states.count("not-run"),
    }  # fmt: skip


def load_trace(path: Path | str) -> Trace:
    """Read and validate one trace file."""
    file = Path(path)
    try:
        data = json.loads(file.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        msg = f"trace {file.name}: {error}"
        raise ValidationError(msg) from None
    return Trace.from_dict(data)


__all__ = [
    "DEFAULT_SECONDS", "DONE", "STATES", "Trace", "TraceTask", "critical_path", "load_trace", "progress",
]  # fmt: skip
