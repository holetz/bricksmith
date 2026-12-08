"""Replay a recorded queue run under the queue's dispatch rules, with its outcomes and worker startup, and no hindsight.

:func:`observe` reads one run of the run log (:mod:`bricksmith.ops.runlog`): per task its outcome (``succeeded``,
``failed``, ``blocked``, ``skipped``) and the span it took from its first start to its last finish (so retries count),
and per worker process the offset of its first task start from the run's start (its arrival). :func:`estimates` is
what a launcher knows before the run: the median durations of the *other* runs of the log
(:func:`~bricksmith.runner.schedule.durations_from_runs`), never the simulated run's own.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from statistics import median
from typing import TYPE_CHECKING

from bricksmith.ops.runlog import BLOCKED, FAILED, RunLog
from bricksmith.runner.schedule import HISTORY_RUNS, durations_from_runs

if TYPE_CHECKING:
    from collections.abc import Mapping

    from bricksmith.ops.runlog import RunRecord, TaskRecord

SUCCEEDED = "succeeded"
SKIPPED = "skipped"
#: The outcomes a recorded task can carry into a simulation.
OUTCOMES = (SUCCEEDED, FAILED, BLOCKED, SKIPPED)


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
    """One task as the run recorded it: its outcome and the seconds it held a worker."""

    task_id: str
    outcome: str
    seconds: float


@dataclass(frozen=True)
class Observation:
    """What a recorded run says: its tasks, its workers' arrival offsets (sorted) and its wall seconds."""

    run_id: str
    plan_fingerprint: str
    tasks: Mapping[str, RecordedTask]
    arrivals: tuple[float, ...]
    wall_seconds: float | None


def _span(task: TaskRecord) -> float:
    start, end = _instant(task.started), _instant(task.finished)
    if start is not None and end is not None and end >= start:
        return end - start
    seconds = task.seconds
    return float(seconds) if isinstance(seconds, int | float) and seconds >= 0 else 0.0


def _outcome(task: TaskRecord) -> str | None:
    if task.state in OUTCOMES:
        return task.state
    return None


def observe(run: RunRecord) -> Observation:
    """Return what ``run`` recorded; a task still running or of an unknown state is left out (unrecorded)."""
    begin = _instant(run.started)
    tasks: dict[str, RecordedTask] = {}
    firsts: dict[str, float] = {}
    last_end: float | None = None
    for task in run.tasks.values():
        outcome = _outcome(task)
        if outcome is not None:
            spent = 0.0 if outcome in (BLOCKED, SKIPPED) else _span(task)
            tasks[task.task_id] = RecordedTask(task.task_id, outcome, spent)
        start, end = _instant(task.started), _instant(task.finished)
        if task.process and start is not None:
            firsts[task.process] = min(firsts.get(task.process, start), start)
        if end is not None:
            last_end = end if last_end is None else max(last_end, end)
    arrivals = tuple(sorted(max(0.0, first - begin) for first in firsts.values())) if begin is not None else ()
    finish = _instant(run.finished) if run.finished else None
    finish = finish if finish is not None else last_end
    wall = finish - begin if begin is not None and finish is not None and finish >= begin else None
    return Observation(run.run_id, run.plan_fingerprint, tasks, arrivals, wall)


def estimates(log: RunLog, run_id: str, *, runs: int = HISTORY_RUNS) -> dict[str, float]:
    """Return the median durations a launcher would have had: the log's other runs, never ``run_id`` itself."""
    return durations_from_runs(RunLog([r for r in log.runs if r.run_id != run_id]), runs=runs)


def median_arrival(arrivals: tuple[float, ...]) -> float:
    """Return the median arrival offset, 0 when no worker was recorded."""
    return float(median(arrivals)) if arrivals else 0.0


__all__ = ["OUTCOMES", "Observation", "RecordedTask", "estimates", "median_arrival", "observe"]
