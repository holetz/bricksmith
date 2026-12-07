"""The load sheet: which periods a plan must build, what that costs, the ceiling it runs under and a verdict.

:func:`build_load_sheet` reads, never writes. For every period task a plan runs it decides each period ``fresh`` or
``build``. A period is fresh only when its table has rows for it (and the partial ledger does not list it), the newest
write of that task for that period is in the table's history and covered the whole slice, that write's code revision
is a clean commit with no change since in the task's file, no table the task reads changed rows after it, and no
upstream entry of the same plan is to be built. Anything else is built, with the first reason that failed; a period
without history is built. A task without a period always builds.

The estimate of a task is its measured duration (the median of its successful runs in the run log) times the periods
it builds; the sheet's estimate is the sum over the measured tasks. The ceiling is the estimate times ``margin`` (at
least :data:`MIN_CEILING` seconds), capped by ``budget``; with an unmeasured task to build it is the budget alone.
The verdict is ``do-not-run`` when nothing is to be built or one period of every task already exceeds the budget,
``reduce`` when an unmeasured task would build more than one period or the load exceeds the budget, and ``run``
otherwise. The sheet carries its plans with the fresh periods skipped;
``run apply --sheet`` runs them under the ceiling.
"""

from __future__ import annotations

import json
import math
import subprocess
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, Protocol

from bricksmith.errors import UsageError
from bricksmith.plan import Plan
from bricksmith.plan.build import plan_again
from bricksmith.plan.model import RUN
from bricksmith.storage.provenance import UNKNOWN, read_history

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence
    from datetime import datetime
    from pathlib import Path

    from bricksmith.graph import TaskGraph
    from bricksmith.plan import PlanEntry
    from bricksmith.runner.periods import PeriodInspector
    from bricksmith.storage.provenance import WriteEvent

FRESH = "fresh"
BUILD = "build"
RUN_VERDICT = "run"
REDUCE = "reduce"
DO_NOT_RUN = "do-not-run"
#: The ceiling's multiple of the estimate when none is given.
DEFAULT_MARGIN = 2.0
#: The lowest ceiling, in seconds, so a short estimate still leaves room for start-up.
MIN_CEILING = 60
SHEET_VERSION = 1


class WriteHistory(Protocol):
    """Lists a table's commits, newest first; it never writes."""

    def history(self, physical: str) -> Sequence[WriteEvent]:
        """Return the commits of ``physical`` (empty when it has none)."""
        ...


class SparkWriteHistory:
    """The Delta history of each table, read once per table through a Spark session."""

    def __init__(self, spark: Callable[[], Any]) -> None:
        """Keep the session factory; the session is resolved on the first read."""
        self._spark = spark
        self._seen: dict[str, tuple[WriteEvent, ...]] = {}

    def history(self, physical: str) -> tuple[WriteEvent, ...]:
        """Return the commits of ``physical``, newest first."""
        if physical not in self._seen:
            self._seen[physical] = read_history(self._spark(), physical)
        return self._seen[physical]


def git_code_check(project_root: Path | str) -> Callable[[str, str], bool]:
    """Return a check that diffs a task file against a write's revision in the project's Git working tree."""

    def changed(revision: str, path: str) -> bool:
        if not revision or revision == UNKNOWN or revision.endswith("+dirty"):
            return True
        try:
            done = subprocess.run(  # noqa: S603 - fixed argv, the revision is one argument
                ["git", "diff", "--quiet", revision, "--", path],  # noqa: S607 - fixed argv, no shell
                cwd=str(project_root),
                capture_output=True,
                check=False,
                timeout=20,
            )
        except (OSError, subprocess.SubprocessError):
            return True
        return done.returncode != 0

    return changed


@dataclass(frozen=True)
class PeriodLoad:
    """One period of one task: ``fresh`` or ``build`` and why."""

    period: str
    state: str
    reason: str

    def to_dict(self) -> dict[str, str]:
        """Return the serializable form."""
        return {"period": self.period, "reason": self.reason, "state": self.state}


@dataclass(frozen=True)
class TaskLoad:
    """What a task's periods cost: asked, fresh, to build and the estimate of building them."""

    task_id: str
    periods: tuple[PeriodLoad, ...]
    seconds_per_period: float | None = None

    @property
    def asked(self) -> int:
        """How many periods the plans asked of the task."""
        return len(self.periods)

    @property
    def fresh(self) -> int:
        """How many asked periods are fresh."""
        return sum(p.state == FRESH for p in self.periods)

    @property
    def build(self) -> int:
        """How many asked periods are to be built."""
        return self.asked - self.fresh

    @property
    def estimate_seconds(self) -> float | None:
        """The measured seconds of one period times the periods to build; ``None`` without a measure."""
        return None if self.seconds_per_period is None else self.seconds_per_period * self.build

    def to_dict(self) -> dict[str, object]:
        """Return the serializable form."""
        return {
            "asked": self.asked, "build": self.build, "estimate_seconds": self.estimate_seconds, "fresh": self.fresh,
            "periods": [p.to_dict() for p in self.periods], "seconds_per_period": self.seconds_per_period,
            "task_id": self.task_id,
        }  # fmt: skip


@dataclass(frozen=True)
class LoadSheet:
    """The verdict on a load, its estimate and ceiling, per task, and the plans that build only what is stale."""

    verdict: str
    reason: str
    tasks: tuple[TaskLoad, ...]
    plans: tuple[Plan, ...]
    estimate_seconds: float | None = None
    ceiling_seconds: int | None = None
    budget_seconds: float | None = None
    margin: float = DEFAULT_MARGIN
    fits: int | None = None
    unmeasured: tuple[str, ...] = field(default_factory=tuple)

    @property
    def timeout_seconds(self) -> int | None:
        """The ceiling a launcher passes as the run's timeout."""
        return self.ceiling_seconds

    def to_dict(self) -> dict[str, object]:
        """Return the serializable form, plans included."""
        return {
            "budget_seconds": self.budget_seconds, "ceiling_seconds": self.ceiling_seconds,
            "estimate_seconds": self.estimate_seconds, "fits": self.fits, "margin": self.margin,
            "plans": [p.to_dict() for p in self.plans], "reason": self.reason,
            "tasks": [t.to_dict() for t in self.tasks], "timeout_seconds": self.timeout_seconds,
            "unmeasured": list(self.unmeasured), "verdict": self.verdict, "version": SHEET_VERSION,
        }  # fmt: skip

    def to_json(self) -> str:
        """Return the sheet as stable JSON."""
        return json.dumps(self.to_dict(), indent=2, sort_keys=True) + "\n"

    @classmethod
    def from_json(cls, text: str) -> LoadSheet:
        """Read a sheet written by :meth:`to_json`; anything else is refused."""
        try:
            data = json.loads(text)
        except ValueError as error:
            msg = f"not a load sheet: {error}"
            raise UsageError(msg) from error
        if not isinstance(data, dict) or data.get("version") != SHEET_VERSION or "verdict" not in data:
            msg = "not a load sheet: write one with run plan --sheet --out FILE"
            raise UsageError(msg)
        tasks = tuple(
            TaskLoad(
                str(t["task_id"]),
                tuple(PeriodLoad(str(p["period"]), str(p["state"]), str(p["reason"])) for p in t["periods"]),
                t.get("seconds_per_period"),
            )
            for t in data["tasks"]
        )
        return cls(
            str(data["verdict"]), str(data["reason"]), tasks, tuple(Plan.from_dict(p) for p in data["plans"]),
            data.get("estimate_seconds"), data.get("ceiling_seconds"), data.get("budget_seconds"),
            float(data.get("margin", DEFAULT_MARGIN)), data.get("fits"), tuple(data.get("unmeasured", ())),
        )  # fmt: skip


def _base(task_id: str) -> str:
    """Return the task id without a batch plan's ``@<period end>`` suffix."""
    return task_id.split("@", 1)[0]


@dataclass(frozen=True)
class _Sources:
    graph: TaskGraph
    history: WriteHistory
    code_changed: Callable[[str, str], bool]
    presence: PeriodInspector | None


def _last_write(events: Sequence[WriteEvent], task: str, period: str) -> WriteEvent | None:
    return next(
        (e for e in events if e.data and e.provenance and e.provenance.task == task and e.provenance.period == period),
        None,
    )


def _changed_inputs(entry: PlanEntry, since: datetime | None, sources: _Sources) -> str:
    """Return the first read table with a data commit newer than ``since``, else ``""``."""
    for read in entry.reads:
        newest = next((e for e in sources.history.history(read.physical) if e.data), None)
        if newest is not None and (since is None or (newest.time is not None and newest.time > since)):
            return read.physical
    return ""


def _period_state(entry: PlanEntry, stale_upstream: set[str], sources: _Sources) -> PeriodLoad:  # noqa: PLR0911
    """Decide whether one entry's period is fresh, and why it is not."""
    assert entry.period is not None  # noqa: S101 - callers pass period entries only
    key, task = entry.period.key, _base(entry.task_id)
    if not entry.targets:
        return PeriodLoad(key, BUILD, "no table to inspect")
    if upstream := sorted(set(entry.depends_on) & stale_upstream):
        return PeriodLoad(key, BUILD, f"upstream {upstream[0]} is built")
    physical = entry.targets[0].physical
    declared = sources.graph.task(task).metadata.get("period")
    column = str(declared["column"]) if isinstance(declared, dict) else ""  # pyright: ignore[reportUnknownArgumentType]
    if sources.presence is not None and column and not sources.presence.has_rows(physical, column, key):
        return PeriodLoad(key, BUILD, "no rows, or a segment rerun left it partial")
    write = _last_write(sources.history.history(physical), task, key)
    if write is None or write.provenance is None:
        return PeriodLoad(key, BUILD, "no write history")
    if write.provenance.slice:
        return PeriodLoad(key, BUILD, f"last write covered only {write.provenance.slice}")
    revision = write.provenance.revision
    if sources.code_changed(revision, entry.path):
        return PeriodLoad(key, BUILD, f"task code changed since {revision[:12] or UNKNOWN}")
    if changed := _changed_inputs(entry, write.time, sources):
        return PeriodLoad(key, BUILD, f"input {changed} rewritten since the last write")
    return PeriodLoad(key, FRESH, f"written by run {write.provenance.run} at {revision[:12]}")


def _sheet_plan(plan: Plan, sources: _Sources, loads: dict[str, list[PeriodLoad]]) -> Plan:
    """Decide every period entry of ``plan`` and return it again with the fresh periods marked present (skipped)."""
    stale: set[str] = set()
    fresh: list[str] = []
    for entry in plan.entries:
        if entry.action != RUN:
            continue
        if entry.period is None:
            stale.add(entry.task_id)
            loads.setdefault(entry.task_id, []).append(PeriodLoad("", BUILD, "not a period task"))
            continue
        state = _period_state(entry, stale, sources)
        loads.setdefault(_base(entry.task_id), []).append(state)
        if state.state == FRESH:
            fresh.append(f"{_base(entry.task_id)}@{state.period}")
        else:
            stale.add(entry.task_id)
    if not fresh:
        return plan
    present = tuple(sorted({*plan.selection.present, *fresh}))
    return plan_again(replace(plan, selection=replace(plan.selection, present=present)), sources.graph)


def build_load_sheet(  # noqa: PLR0913 - one keyword per source and limit
    plans: Sequence[Plan],
    graph: TaskGraph,
    *,
    history: WriteHistory,
    code_changed: Callable[[str, str], bool],
    durations: Mapping[str, float] | None = None,
    presence: PeriodInspector | None = None,
    budget: float | None = None,
    margin: float = DEFAULT_MARGIN,
) -> LoadSheet:
    """Return the load sheet of ``plans``: freshness per task and period, estimate, ceiling, verdict and the plans.

    ``history`` lists each table's commits, ``code_changed(revision, path)`` tells whether a task file changed since a
    write's revision, ``durations`` are measured seconds per task id and ``presence`` the ``--skip-present`` inspector
    (``None``: rows are not inspected). ``budget`` caps the ceiling and judges the load; ``margin`` multiplies the
    estimate into the ceiling.
    """
    if margin < 1:
        msg = f"the ceiling margin must be at least 1, got {margin}"
        raise UsageError(msg)
    if budget is not None and budget <= 0:
        msg = f"the budget must be positive, got {budget}"
        raise UsageError(msg)
    sources = _Sources(graph, history, code_changed, presence)
    loads: dict[str, list[PeriodLoad]] = {}
    sheet_plans = tuple(_sheet_plan(plan, sources, loads) for plan in plans)
    known = durations or {}
    tasks = tuple(TaskLoad(task, tuple(periods), known.get(task)) for task, periods in loads.items())
    building = [t for t in tasks if t.build]
    unmeasured = tuple(t.task_id for t in building if t.seconds_per_period is None)
    measured = [t.estimate_seconds for t in building if t.estimate_seconds is not None]
    estimate = float(sum(measured)) if measured else None
    ceiling = max(math.ceil(estimate * margin), MIN_CEILING) if estimate is not None and not unmeasured else None
    if budget is not None:
        ceiling = min(ceiling, math.floor(budget)) if ceiling is not None else math.floor(budget)
    verdict, reason, fits = _verdict(building, unmeasured, estimate, budget)
    return LoadSheet(verdict, reason, tasks, sheet_plans, estimate, ceiling, budget, margin, fits, unmeasured)


def _verdict(
    building: Sequence[TaskLoad], unmeasured: Sequence[str], estimate: float | None, budget: float | None
) -> tuple[str, str, int | None]:
    """Return the verdict, its reason and, when the load must shrink to fit a budget, how many periods fit."""
    if not building:
        return DO_NOT_RUN, "every asked period is fresh", None
    wide = [t for t in unmeasured if next(b for b in building if b.task_id == t).build > 1]
    if wide:
        return REDUCE, f"no measured duration for {wide[0]}: build one period first to measure it", 1
    if budget is None or estimate is None or estimate <= budget:
        return RUN_VERDICT, "the load fits" if budget is not None else "measured load, no budget given", None
    one_round = sum(t.seconds_per_period or 0.0 for t in building)
    if one_round > budget:
        return DO_NOT_RUN, f"one period of every task takes {one_round:.0f} s, over the budget of {budget:.0f} s", 0
    fits = max(1, math.floor(budget / one_round)) if one_round else 1
    return REDUCE, f"estimate {estimate:.0f} s exceeds the budget of {budget:.0f} s; {fits} period(s) fit", fits
