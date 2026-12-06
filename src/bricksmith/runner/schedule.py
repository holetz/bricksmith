"""Which ready tasks start first: longest remaining path from past durations, under a concurrency and weight limit.

:func:`durations_from_runs` estimates each task's duration from the successful tasks of a run log
(:mod:`bricksmith.ops.runlog`). :func:`remaining_paths` gives each plan entry the longest sum of estimated
durations from it to the end of the plan, itself included. :func:`pick` chooses which ready entries start now:
the longest remaining path first (plan order without estimates), at most ``limit`` running and, with
``max_weight``, a total running weight within it. A task's weight is the optional ``weight`` of its declared
``ops`` sizes (default 1); an entry heavier than the limit runs alone.
"""

from __future__ import annotations

from statistics import median
from typing import TYPE_CHECKING

from bricksmith.errors import ValidationError

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from bricksmith.ops.runlog import RunLog
    from bricksmith.plan import PlanEntry

#: How many of the most recent runs feed the estimates.
HISTORY_RUNS = 10
#: The estimate of a task when the history knows no task at all, in seconds.
DEFAULT_SECONDS = 1.0
_SUCCEEDED = "succeeded"


def durations_from_runs(log: RunLog, *, runs: int = HISTORY_RUNS) -> dict[str, float]:
    """Return, per task id, the median seconds of its successful records in the ``runs`` most recent runs."""
    samples: dict[str, list[float]] = {}
    for run in log.runs[:runs]:
        for task in run.tasks.values():
            if task.state == _SUCCEEDED and isinstance(task.seconds, int | float) and task.seconds >= 0:
                samples.setdefault(task.task_id, []).append(float(task.seconds))
    return {task_id: float(median(values)) for task_id, values in samples.items()}


def remaining_paths(entries: Sequence[PlanEntry], durations: Mapping[str, float]) -> dict[str, float]:
    """Return each entry's longest path of estimated seconds to the end of ``entries``, itself included.

    ``entries`` are in plan order (dependencies first). A task the estimates do not know takes the median of the
    known estimates, :data:`DEFAULT_SECONDS` when none is known.
    """
    known = [durations[e.task_id] for e in entries if e.task_id in durations]
    fallback = float(median(known)) if known else DEFAULT_SECONDS
    ids = {e.task_id for e in entries}
    children: dict[str, list[str]] = {}
    for entry in entries:
        for upstream in entry.depends_on:
            if upstream in ids:
                children.setdefault(upstream, []).append(entry.task_id)
    paths: dict[str, float] = {}
    for entry in reversed(entries):
        tail = max((paths.get(c, 0.0) for c in children.get(entry.task_id, ())), default=0.0)
        paths[entry.task_id] = durations.get(entry.task_id, fallback) + tail
    return paths


def weight_of(entry: PlanEntry) -> int:
    """Return the ``weight`` of the entry's declared ``ops`` sizes (default 1); it must be an integer of at least 1."""
    value = entry.ops.get("weight", 1) if entry.ops else 1
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        msg = f"{entry.task_id}: ops weight must be an integer of at least 1, got {value!r}"
        raise ValidationError(msg)
    return value


def pick(  # noqa: PLR0913 - the selection's whole input
    ready: Sequence[PlanEntry],
    *,
    running: int,
    running_weight: int,
    limit: int,
    max_weight: int | None = None,
    priority: Mapping[str, float] | None = None,
    order: Mapping[str, int] | None = None,
) -> list[PlanEntry]:
    """Return the ready entries to start now, in start order.

    With ``priority`` (remaining paths) the longest path goes first, ties in plan ``order`` (default: the order of
    ``ready``); without it, plan order. An entry starts while fewer than ``limit`` run and, with ``max_weight``,
    while its weight fits, or nothing runs at all. One that does not fit lets lighter entries behind it start.
    """
    index = order if order is not None else {e.task_id: i for i, e in enumerate(ready)}
    if priority is not None:
        ranked = sorted(ready, key=lambda e: (-priority.get(e.task_id, 0.0), index.get(e.task_id, 0)))
    else:
        ranked = sorted(ready, key=lambda e: index.get(e.task_id, 0))
    chosen: list[PlanEntry] = []
    count, weight = running, running_weight
    for entry in ranked:
        if count >= limit:
            break
        need = weight_of(entry)
        if max_weight is not None and count > 0 and weight + need > max_weight:
            continue
        chosen.append(entry)
        count, weight = count + 1, weight + need
    return chosen


__all__ = ["DEFAULT_SECONDS", "HISTORY_RUNS", "durations_from_runs", "pick", "remaining_paths", "weight_of"]
