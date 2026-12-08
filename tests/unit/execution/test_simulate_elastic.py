"""The elastic launcher in the simulator: less idle time than the fixed pool, no longer wall time, within a ceiling."""

from __future__ import annotations

import random

import pytest

from bricksmith.errors import ValidationError
from bricksmith.plan import Plan, PlanEntry, Selection
from bricksmith.runner.launcher import ClassPolicy, LauncherSettings
from bricksmith.runner.simulate import (
    Observation,
    RecordedTask,
    Settings,
    measured_startup,
    simulate,
)

STARTUP = 60.0


def entry(task_id: str, *depends_on: str) -> PlanEntry:
    return PlanEntry(task_id, "run", "selected", "root", "task", "x.py", "X", depends_on=depends_on)


def observed(seconds: dict[str, float], outcomes: dict[str, str] | None = None) -> Observation:
    tasks = {t: RecordedTask(t, (outcomes or {}).get(t, "succeeded"), s) for t, s in seconds.items()}
    return Observation("r1", "", tasks, {}, None)


def fan_then_chain(width: int = 8, chain: int = 3, seconds: float = 600.0) -> tuple[Plan, dict[str, float]]:
    fan = [entry(f"f{i}") for i in range(width)]
    tail = [entry("c0", *(e.task_id for e in fan))]
    tail += [entry(f"c{i}", f"c{i - 1}") for i in range(1, chain)]
    entries = (*fan, *tail)
    return Plan(Selection(), "graph-1", entries), {e.task_id: seconds for e in entries}


def elastic(most: int = 4, rate: float = 1.0, ceiling: float = 100.0) -> LauncherSettings:
    return LauncherSettings(ceiling, {"default": ClassPolicy(STARTUP, rate, most)})


def test_elastic_idles_less_than_the_fixed_pool_without_a_longer_wall() -> None:
    plan, seconds = fan_then_chain()
    fixed = simulate(plan, observed(seconds), seconds, Settings({"default": 4}, STARTUP, {"default": 1.0}))
    grown = simulate(plan, observed(seconds), seconds, launcher=elastic())
    assert grown.elastic
    assert not fixed.elastic
    assert grown.wall_seconds <= fixed.wall_seconds
    assert grown.idle_hours < fixed.idle_hours
    assert grown.cost is not None
    assert fixed.cost is not None
    assert grown.cost < fixed.cost
    assert all(t.outcome == "succeeded" for t in grown.tasks)


@pytest.mark.parametrize("seed", range(40))
def test_on_random_wide_runs_the_elastic_replay_idles_less(seed: int) -> None:
    rng = random.Random(seed)  # noqa: S311 - reproducible test data, not secrets
    width, chain = rng.randint(4, 12), rng.randint(2, 5)
    plan, seconds = fan_then_chain(width, chain, rng.choice((300.0, 600.0, 900.0)))
    most = rng.randint(2, 4)
    fixed = simulate(plan, observed(seconds), seconds, Settings({"default": most}, STARTUP))
    grown = simulate(plan, observed(seconds), seconds, launcher=elastic(most))
    assert grown.wall_seconds <= fixed.wall_seconds
    assert grown.idle_hours < fixed.idle_hours


def test_quick_tasks_run_on_one_worker() -> None:
    entries = tuple(entry(f"q{i}") for i in range(10))
    seconds = {e.task_id: 5.0 for e in entries}
    result = simulate(Plan(Selection(), "g", entries), observed(seconds), seconds, launcher=elastic())
    assert len(result.workers) == 1


@pytest.mark.parametrize("ceiling", [1.0, 2.0, 3.0, 5.5])
def test_the_cost_per_hour_never_exceeds_the_ceiling(ceiling: float) -> None:
    plan, seconds = fan_then_chain(width=10)
    result = simulate(plan, observed(seconds), seconds, launcher=elastic(most=8, rate=1.0, ceiling=ceiling))
    assert result.peak_cost_per_hour is not None
    assert result.peak_cost_per_hour <= ceiling
    assert all(t.outcome == "succeeded" for t in result.tasks)


def test_a_ceiling_that_admits_no_worker_is_refused() -> None:
    plan, seconds = fan_then_chain(width=2)
    with pytest.raises(ValidationError, match="ceiling admits no worker"):
        simulate(plan, observed(seconds), seconds, launcher=elastic(rate=2.0, ceiling=1.0))


def test_a_failure_keeps_its_dependents_blocked_elastically() -> None:
    plan, seconds = fan_then_chain(width=3, chain=2)
    result = simulate(plan, observed(seconds, {"f1": "failed"}), seconds, launcher=elastic())
    states = {t.task_id: t.outcome for t in result.tasks}
    assert states["f1"] == "failed"
    assert states["c0"] == states["c1"] == "blocked"


def test_a_zero_startup_worker_takes_work_at_once() -> None:
    plan, seconds = fan_then_chain(width=2, chain=1)
    settings = LauncherSettings(100.0, {"default": ClassPolicy(0.0, 1.0, 2)})
    result = simulate(plan, observed(seconds), seconds, launcher=settings)
    assert result.wall_seconds == pytest.approx(1200.0)


def test_measured_startup_is_each_class_median_arrival() -> None:
    plan, seconds = fan_then_chain(width=2, chain=1)
    tasks = {t: RecordedTask(t, "succeeded", s, f"p{t}") for t, s in seconds.items()}
    observation = Observation("r1", "", tasks, {"pf0": 30.0, "pf1": 90.0, "pc0": 10.0}, None)
    assert measured_startup(plan, observation) == {"default": pytest.approx(30.0)}
    assert measured_startup(plan, observed(seconds)) == {"default": 0.0}


def test_the_elastic_result_serializes_its_workers() -> None:
    plan, seconds = fan_then_chain(width=2, chain=1)
    data = simulate(plan, observed(seconds), seconds, launcher=elastic()).to_dict()
    assert data["elastic"] is True
    assert data["workers"]
    assert data["peak_cost_per_hour"] is not None
