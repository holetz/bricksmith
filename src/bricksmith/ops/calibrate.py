"""A calibration proposal: a profile and a weight per task, and a drift flag, from the metrics of past runs.

:func:`propose` reads the per-task Spark metrics rows of a run log (``task.spark``, spec 320)
and, per task, takes the median over its measured runs. A task is ``heavy`` when it spills to memory or disk or its
median CPU time reaches ``cpu_heavy`` seconds, ``light`` when the median CPU time is below ``cpu_light`` seconds and
the median shuffle volume is small, else ``standard``; the weight is the scheduler's ``ops = {"weight": N}``
(``light`` 1, ``standard`` 2, ``heavy`` 4). The median duration of the newest runs against the older ones flags a
task that got ``slower`` or ``faster``. Nothing is applied: the result is a proposal to review, and a task without
measured runs is reported as ``insufficient`` with the reason, never guessed.
"""

from __future__ import annotations

from dataclasses import dataclass
from statistics import median
from typing import TYPE_CHECKING, Any

from bricksmith.runner.schedule import HISTORY_RUNS, weight_of

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from bricksmith.ops.runlog import RunLog
    from bricksmith.plan.model import Plan

#: Median CPU seconds from which a task is ``heavy`` / below which it can be ``light``.
CPU_HEAVY = 900.0
CPU_LIGHT = 60.0
#: Median shuffle bytes (read plus write) below which a task can be ``light``.
SHUFFLE_LIGHT = 100 * 1024 * 1024
#: Proposed weight per profile.
WEIGHTS = {"light": 1, "standard": 2, "heavy": 4}
#: Newest measured runs compared with the older ones, and the default ratio that flags a drift.
DRIFT_RECENT = 3
DRIFT_RATIO = 1.5
INSUFFICIENT = "insufficient"


@dataclass(frozen=True)
class Proposal:
    """The proposal for one task."""

    task_id: str
    runs: int
    seconds: float | None = None
    cpu_seconds: float | None = None
    profile: str = INSUFFICIENT
    weight: int | None = None
    declared_weight: int | None = None
    drift: str = ""
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        """Return the proposal as JSON-able fields."""
        return {
            "task_id": self.task_id, "runs": self.runs, "seconds": self.seconds, "cpu_seconds": self.cpu_seconds,
            "profile": self.profile, "weight": self.weight, "declared_weight": self.declared_weight,
            "drift": self.drift, "note": self.note,
        }  # fmt: skip


@dataclass(frozen=True)
class Calibration:
    """The proposals of a run log, one per task, in task-id order."""

    proposals: tuple[Proposal, ...]
    thresholds: Mapping[str, float]

    def to_dict(self) -> dict[str, Any]:
        """Return the calibration as JSON-able fields; ``applied`` is always false."""
        return {
            "applied": False,
            "thresholds": dict(self.thresholds),
            "tasks": [p.to_dict() for p in self.proposals],
        }

    def to_text(self) -> str:
        """Render the proposal as a table to review; nothing here is applied."""
        t = self.thresholds
        lines = [
            'Calibration proposal (nothing is applied; review it, then set `ops = {"weight": N}` per task)',
            (
                f"thresholds: heavy at median CPU >= {t['cpu_heavy']:g}s or any spill; "
                f"light below {t['cpu_light']:g}s CPU and {int(t['shuffle_light'])} shuffle bytes; "
                f"drift ratio {t['drift_ratio']:g}"
            ),
            "",
        ]
        if not self.proposals:
            lines.append("no tasks in the run log")
            return "\n".join(lines)
        rows = [("task", "runs", "seconds", "cpu_s", "profile", "weight", "declared", "drift", "note")]
        rows.extend(
            (
                p.task_id, str(p.runs), _num(p.seconds), _num(p.cpu_seconds), p.profile, _num(p.weight),
                _num(p.declared_weight), p.drift or "-", p.note,
            )
            for p in self.proposals
        )  # fmt: skip
        widths = [max(len(row[i]) for row in rows) for i in range(len(rows[0]) - 1)]
        lines.extend("  ".join(cell.ljust(widths[i]) for i, cell in enumerate(row[:-1])) + f"  {row[-1]}".rstrip()
                     for row in rows)  # fmt: skip
        return "\n".join(lines)


def _num(value: float | None) -> str:
    return "-" if value is None else f"{value:g}"


def _profile(rows: Sequence[Mapping[str, Any]], cpu_heavy: float, cpu_light: float) -> str:
    def med(field: str) -> float:
        return float(median(float(r.get(field) or 0) for r in rows))

    spill = med("memory_spill_bytes") > 0 or med("disk_spill_bytes") > 0
    cpu = med("cpu_seconds")
    shuffle = float(
        median(float(r.get("shuffle_read_bytes") or 0) + float(r.get("shuffle_write_bytes") or 0) for r in rows)
    )
    if spill or cpu >= cpu_heavy:
        return "heavy"
    if cpu < cpu_light and shuffle < SHUFFLE_LIGHT:
        return "light"
    return "standard"


def _drift(seconds: Sequence[float], ratio: float) -> tuple[str, str]:
    """Return the drift flag (``slower``/``faster``/``""``) and a note, from durations newest first."""
    recent, older = seconds[:DRIFT_RECENT], seconds[DRIFT_RECENT:]
    if len(recent) < DRIFT_RECENT or len(older) < DRIFT_RECENT:
        return "", "not enough runs for drift"
    base = float(median(older))
    if base <= 0:
        return "", ""
    change = float(median(recent)) / base
    if change > ratio:
        return "slower", f"last {DRIFT_RECENT} runs are {change:.2f}x the median of the earlier ones"
    if change < 1 / ratio:
        return "faster", f"last {DRIFT_RECENT} runs are {change:.2f}x the median of the earlier ones"
    return "", ""


def propose(  # noqa: PLR0913 - the thresholds are the knobs of the proposal
    log: RunLog,
    plan: Plan | None = None,
    *,
    runs: int = HISTORY_RUNS,
    drift_ratio: float = DRIFT_RATIO,
    cpu_heavy: float = CPU_HEAVY,
    cpu_light: float = CPU_LIGHT,
) -> Calibration:
    """Return the calibration proposal of the ``runs`` newest runs of ``log``; ``plan`` adds the declared weights."""
    recent = type(log)(log.runs[:runs])
    declared = {e.task_id: weight_of(e) for e in plan.entries} if plan is not None else {}
    measured: dict[str, list[dict[str, Any]]] = {}
    seen: dict[str, str] = {}
    for run in recent.runs:
        for task_id, task in run.tasks.items():
            if task.spark and task.spark.get("available"):
                row = dict(task.spark)
                row["seconds"] = task.seconds if task.seconds is not None else row.get("seconds")
                measured.setdefault(task_id, []).append(row)
            elif task.spark:
                seen[task_id] = str(task.spark.get("note") or "metrics unavailable")
            else:
                seen.setdefault(task_id, "no metrics rows: run with --spark-metrics on a classic cluster")
    proposals = []
    for task_id in sorted(set(seen) | set(measured)):
        rows = measured.get(task_id, [])
        weight = declared.get(task_id)
        if not rows:
            proposals.append(Proposal(task_id, 0, declared_weight=weight, note=seen[task_id]))
            continue
        seconds = [float(r["seconds"]) for r in rows if isinstance(r.get("seconds"), int | float)]
        profile = _profile(rows, cpu_heavy, cpu_light)
        flag, note = _drift(seconds, drift_ratio)
        proposals.append(
            Proposal(
                task_id, len(rows), float(median(seconds)) if seconds else None,
                float(median(float(r.get("cpu_seconds") or 0) for r in rows)), profile, WEIGHTS[profile], weight,
                flag, note,
            )
        )  # fmt: skip
    thresholds = {
        "cpu_heavy": cpu_heavy,
        "cpu_light": cpu_light,
        "shuffle_light": SHUFFLE_LIGHT,
        "drift_ratio": drift_ratio,
    }
    return Calibration(tuple(proposals), thresholds)


__all__ = ["CPU_HEAVY", "CPU_LIGHT", "DRIFT_RATIO", "WEIGHTS", "Calibration", "Proposal", "propose"]
