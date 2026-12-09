"""Route a task to an accelerated-engine worker class only when measurement shows a gain over its cost factor.

An accelerated engine is a worker class that costs :attr:`EngineClass.cost_factor` times the standard class's rate per
hour. A task runs faster on it only sometimes, so :func:`measure` runs each task of a small slice on both classes
(through an executor the caller provides; nothing here starts compute) and :func:`from_runs` reads the same pair from
two recorded runs of the slice. :func:`decide` turns the measurements into a table, one :class:`Decision` per task:

* **gain**: the accelerated cost is below the standard cost, that is the gain (standard seconds over accelerated
  seconds) exceeds the cost factor; equal is not a gain;
* **ceiling**: the standard run exceeded the task's ceiling and the accelerated one finished within its own, so the
  task is routed whatever the ratio, since the standard class cannot finish it;
* otherwise the task stays on the standard class (``no gain``, or ``no class finishes`` when both exceeded).

The result is a proposal, never a change: :class:`Routing` renders as a reviewed declaration (a JSON file and the
``ops = {"worker_class": NAME}`` line to put into each task by hand). :func:`compare` replays a recorded run with and
without the routing in the elastic simulator and reports whether the routed one costs no more.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from bricksmith.errors import ValidationError
from bricksmith.runner.launcher import ClassPolicy, LauncherSettings
from bricksmith.runner.simulate import DEFAULT_CLASS, SUCCEEDED, simulate

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    from bricksmith.ops.runlog import RunLog
    from bricksmith.plan.model import Plan, PlanEntry
    from bricksmith.runner.ceiling import TaskCeilings
    from bricksmith.runner.simulate import Observation, SimulationResult

#: The default name of the accelerated class.
ACCELERATED_CLASS = "accelerated"
#: Tasks a measurement slice holds unless told otherwise.
SLICE_LIMIT = 5
#: The version of the proposal file.
PROPOSAL_VERSION = 1
GAIN, CEILING, NO_GAIN, NONE_FINISHES = "gain", "ceiling", "no gain", "no class finishes"
_HOUR = 3600.0


@dataclass(frozen=True)
class EngineClass:
    """The accelerated worker class: its name and its rate per hour as a multiple of the standard class's."""

    name: str = ACCELERATED_CLASS
    cost_factor: float = 1.0

    def __post_init__(self) -> None:
        """Refuse an empty name or a factor that is not positive."""
        if not self.name.strip():
            msg = "an engine class needs a name"
            raise ValidationError(msg)
        if self.cost_factor <= 0:
            msg = f"engine class {self.name}: the cost factor must be above 0, got {self.cost_factor}"
            raise ValidationError(msg)


@dataclass(frozen=True)
class Measurement:
    """One task's seconds on each class, and whether either run exceeded the task's ceiling."""

    task_id: str
    standard_seconds: float
    accelerated_seconds: float
    standard_exceeded: bool = False
    accelerated_exceeded: bool = False

    def __post_init__(self) -> None:
        """Refuse a negative duration."""
        if self.standard_seconds < 0 or self.accelerated_seconds < 0:
            msg = f"{self.task_id}: a measured duration must be at least 0 seconds"
            raise ValidationError(msg)


@dataclass(frozen=True)
class Decision:
    """One row of the table: both durations and costs, the gain, and whether the task is routed and why."""

    task_id: str
    standard_seconds: float
    accelerated_seconds: float
    standard_cost: float
    accelerated_cost: float
    gain: float | None
    route: bool
    reason: str

    def to_dict(self) -> dict[str, object]:
        """Return the JSON form."""
        return {
            "accelerated_cost": self.accelerated_cost, "accelerated_seconds": self.accelerated_seconds,
            "gain": self.gain, "reason": self.reason, "route": self.route, "standard_cost": self.standard_cost,
            "standard_seconds": self.standard_seconds, "task_id": self.task_id,
        }  # fmt: skip


def _judge(item: Measurement, standard_rate: float, engine: EngineClass) -> Decision:
    standard_cost = item.standard_seconds / _HOUR * standard_rate
    accelerated_cost = item.accelerated_seconds / _HOUR * standard_rate * engine.cost_factor
    gain = item.standard_seconds / item.accelerated_seconds if item.accelerated_seconds else None
    if item.standard_exceeded and item.accelerated_exceeded:
        route, reason = False, NONE_FINISHES
    elif item.standard_exceeded:
        route, reason = True, CEILING
    elif item.accelerated_exceeded:
        route, reason = False, NO_GAIN
    elif item.standard_seconds > 0 and item.accelerated_seconds * engine.cost_factor < item.standard_seconds:
        route, reason = True, GAIN
    else:
        route, reason = False, NO_GAIN
    return Decision(
        item.task_id, item.standard_seconds, item.accelerated_seconds, standard_cost, accelerated_cost, gain,
        route, reason,
    )  # fmt: skip


@dataclass(frozen=True)
class Routing:
    """The proposal: the table, the engine class and the standard class and rate it was measured against."""

    engine: EngineClass
    standard: str
    standard_rate: float
    decisions: tuple[Decision, ...]

    @property
    def routed(self) -> tuple[str, ...]:
        """The tasks proposed for the accelerated class."""
        return tuple(d.task_id for d in self.decisions if d.route)

    def ops_lines(self) -> dict[str, str]:
        """Return, per routed task, the declaration to put into it by hand."""
        return dict.fromkeys(self.routed, f'ops = {{"worker_class": "{self.engine.name}"}}')

    def to_dict(self) -> dict[str, object]:
        """Return the JSON form of the proposal file."""
        return {
            "cost_factor": self.engine.cost_factor, "decisions": [d.to_dict() for d in self.decisions],
            "engine_class": self.engine.name, "routed": list(self.routed), "standard_class": self.standard,
            "standard_rate_per_hour": self.standard_rate, "version": PROPOSAL_VERSION,
        }  # fmt: skip

    def to_json(self) -> str:
        """Return the proposal file's text."""
        return json.dumps(self.to_dict(), indent=2, sort_keys=True) + "\n"

    def table(self) -> str:
        """Return the table as text: both durations, both costs and the decision per task."""
        lines = ["task  standard_s  accelerated_s  standard_cost  accelerated_cost  decision"]
        for d in self.decisions:
            verdict = f"route ({d.reason})" if d.route else f"keep ({d.reason})"
            lines.append(
                f"{d.task_id}  {d.standard_seconds:.0f}  {d.accelerated_seconds:.0f}  {d.standard_cost:.4f}  "
                f"{d.accelerated_cost:.4f}  {verdict}"
            )
        return "\n".join(lines)


def decide(
    measurements: Sequence[Measurement],
    standard_rate: float,
    engine: EngineClass,
    *,
    standard: str = DEFAULT_CLASS,
) -> Routing:
    """Return the proposal for ``measurements``: the table and the tasks whose routing is justified."""
    if standard_rate < 0:
        msg = "the standard rate per hour must be at least 0"
        raise ValidationError(msg)
    if not measurements:
        msg = "nothing was measured: a routing proposal needs at least one task"
        raise ValidationError(msg)
    return Routing(engine, standard, standard_rate, tuple(_judge(m, standard_rate, engine) for m in measurements))


def measure(  # noqa: PLR0913 - the slice, its executor and what to compare it with
    entries: Sequence[PlanEntry],
    execute: Callable[[PlanEntry, str], float],
    *,
    standard: str = DEFAULT_CLASS,
    engine: EngineClass | None = None,
    limit: int = SLICE_LIMIT,
    ceilings: TaskCeilings | None = None,
) -> tuple[Measurement, ...]:
    """Run at most ``limit`` of ``entries`` on the standard class and on the accelerated one.

    ``execute(entry, class_name)`` runs the entry (a small slice of it) on that class and returns the seconds it took;
    this library starts no compute. With ``ceilings`` a run longer than the task's base ceiling counts as exceeding it.
    """
    chosen = engine or EngineClass()
    if limit < 1:
        msg = "a measurement slice needs at least 1 task"
        raise ValidationError(msg)
    if not entries:
        msg = "nothing to measure: the slice is empty"
        raise ValidationError(msg)
    found: list[Measurement] = []
    for item in entries[:limit]:
        standard_seconds = float(execute(item, standard))
        accelerated_seconds = float(execute(item, chosen.name))
        ceiling = ceilings.base(item.task_id) if ceilings is not None else None
        found.append(
            Measurement(
                item.task_id,
                standard_seconds,
                accelerated_seconds,
                ceiling is not None and standard_seconds > ceiling,
                ceiling is not None and accelerated_seconds > ceiling,
            )
        )
    return tuple(found)


def from_runs(
    log: RunLog, standard_run: str, accelerated_run: str, ceilings: TaskCeilings | None = None
) -> tuple[tuple[Measurement, ...], dict[str, str]]:
    """Return the measurements two recorded slice runs give, and why each other task was left out.

    A task counts when it succeeded in both runs; the first run executed the slice on the standard class and the second
    on the accelerated one.
    """
    first, second = log.get(standard_run), log.get(accelerated_run)
    for name, run in ((standard_run, first), (accelerated_run, second)):
        if run is None:
            msg = f"no run {name} in the run log"
            raise ValidationError(msg)
    assert first is not None  # noqa: S101 - narrowed by the loop above for the type checker
    assert second is not None  # noqa: S101
    found: list[Measurement] = []
    skipped: dict[str, str] = {}
    for task_id in sorted(set(first.tasks) | set(second.tasks)):
        one, two = first.tasks.get(task_id), second.tasks.get(task_id)
        if one is None or two is None:
            skipped[task_id] = f"not in the {'standard' if one is None else 'accelerated'} run"
        elif one.state != SUCCEEDED or two.state != SUCCEEDED:
            skipped[task_id] = f"did not succeed in both runs ({one.state}, {two.state})"
        else:
            ceiling = ceilings.base(task_id) if ceilings is not None else None
            seconds = (float(one.seconds or 0.0), float(two.seconds or 0.0))
            found.append(Measurement(task_id, *seconds, ceiling is not None and seconds[0] > ceiling,
                                     ceiling is not None and seconds[1] > ceiling))  # fmt: skip
    return tuple(found), skipped


@dataclass(frozen=True)
class RoutingComparison:
    """The same recorded run replayed without and with the routing, elastic under one launcher."""

    without: SimulationResult
    with_routing: SimulationResult

    @property
    def no_more_costly(self) -> bool:
        """Whether the routed replay costs no more than the plain one (both priced; an unpriced one is not)."""
        before, after = self.without.cost, self.with_routing.cost
        return before is not None and after is not None and after <= before + 1e-9

    def to_dict(self) -> dict[str, object]:
        """Return the JSON form."""
        return {
            "no_more_costly": self.no_more_costly, "with_routing": self.with_routing.to_dict(),
            "without": self.without.to_dict(),
        }  # fmt: skip


def compare(
    plan: Plan,
    observed: Observation,
    durations: Mapping[str, float],
    routing: Routing,
    launcher: LauncherSettings,
) -> RoutingComparison:
    """Replay ``observed`` without and with ``routing`` under the elastic ``launcher``.

    The routed tasks take the accelerated class, whose policy is the standard class's with its rate times the cost
    factor, and the seconds measured on it; every other task and class is untouched.
    """
    seconds = {d.task_id: d.accelerated_seconds for d in routing.decisions if d.route}
    entries = tuple(
        replace(e, ops={**e.ops, "worker_class": routing.engine.name}) if e.task_id in seconds else e
        for e in plan.entries
    )
    base = launcher.policy(routing.standard)
    policy = ClassPolicy(
        base.startup_seconds, base.rate_per_hour * routing.engine.cost_factor, base.max_workers, base.exclusive
    )
    routed_launcher = LauncherSettings(
        launcher.ceiling_per_hour, {**launcher.classes, routing.engine.name: policy}, launcher.default
    )
    tasks = {
        t: replace(r, seconds=seconds[t]) if t in seconds and r.outcome == SUCCEEDED else r
        for t, r in observed.tasks.items()
    }
    quicker = {t: seconds.get(t, s) for t, s in durations.items()}
    before = simulate(plan, observed, durations, launcher=launcher)
    after = simulate(
        replace(plan, entries=entries), replace(observed, plan_fingerprint="", tasks=tasks), quicker,
        launcher=routed_launcher,
    )  # fmt: skip
    return RoutingComparison(before, after)


__all__ = [
    "ACCELERATED_CLASS",
    "CEILING",
    "GAIN",
    "NONE_FINISHES",
    "NO_GAIN",
    "SLICE_LIMIT",
    "Decision",
    "EngineClass",
    "Measurement",
    "Routing",
    "RoutingComparison",
    "compare",
    "decide",
    "from_runs",
    "measure",
]
