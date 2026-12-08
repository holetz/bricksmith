"""Simulated dispatch always progresses: seeded random plans, weights, pools and outcomes, checked by property."""

from __future__ import annotations

import random
from datetime import UTC, datetime, timedelta

import pytest

from bricksmith.ops.events import RUN_STARTED, TASK_FINISHED, TASK_STARTED, Event
from bricksmith.ops.runlog import parse_runs
from bricksmith.plan import Plan, PlanEntry, Selection
from bricksmith.runner.simulate import OUTCOMES, Settings, SimulatedTask, SimulationResult, observe, simulate

T0 = datetime(2026, 1, 5, tzinfo=UTC)
SEEDS = range(200)


def at(seconds: float) -> str:
    return (T0 + timedelta(seconds=seconds)).isoformat(timespec="milliseconds")


def random_case(seed: int) -> tuple[Plan, list[str], Settings, dict[str, float]]:
    """A random DAG with weights and classes, a recorded run log of its outcomes, settings and estimates."""
    rng = random.Random(seed)  # noqa: S311 - reproducible test data, not secrets
    size = rng.randint(1, 14)
    entries: list[PlanEntry] = []
    for index in range(size):
        upstream = tuple(f"t{j}" for j in range(index) if rng.random() < 0.25)
        ops = {"weight": rng.randint(1, 4), "worker_class": rng.choice(("default", "default", "big"))}
        entries.append(
            PlanEntry(f"t{index}", "run", "selected", "root", "task", "x.py", "X", depends_on=upstream, ops=ops)
        )
    plan = Plan(Selection(), "graph", tuple(entries))
    lines = [Event(RUN_STARTED, "now", plan.fingerprint, time=at(0)).to_json_line()]
    for index, item in enumerate(entries):
        start, spent = float(index), float(rng.randint(1, 50))
        state = "failed" if rng.random() < 0.15 else "succeeded"
        worker = f"w{rng.randint(1, 3)}"
        offset = rng.randint(0, 30)
        lines.append(Event(TASK_STARTED, "now", plan.fingerprint, time=at(start + offset), task_id=item.task_id,
                           attempt=1, fields={"process": worker}).to_json_line())  # fmt: skip
        lines.append(Event(TASK_FINISHED, "now", plan.fingerprint, time=at(start + offset + spent),
                           task_id=item.task_id, attempt=1, seconds=spent, state=state).to_json_line())  # fmt: skip
    settings = Settings(
        workers={"default": rng.randint(1, 4)} if rng.random() < 0.5 else {},
        startup=float(rng.randint(0, 20)) if rng.random() < 0.3 else None,
        max_weight=rng.choice((None, 2, 3, 4)),
    )
    estimates = {e.task_id: float(rng.randint(1, 60)) for e in entries if rng.random() < 0.7}
    return plan, lines, settings, estimates


def _run(seed: int) -> tuple[Plan, Settings, SimulationResult]:
    plan, lines, settings, estimates = random_case(seed)
    run = parse_runs(lines).get("now")
    assert run is not None
    return plan, settings, simulate(plan, observe(run), estimates, settings)


def _ready_at(task: SimulatedTask, plan: Plan, done: dict[str, SimulatedTask], moment: float) -> bool:
    upstream = plan.entry(task.task_id).depends_on
    return all(done[d].outcome in ("succeeded", "skipped") and done[d].end <= moment for d in upstream)


@pytest.mark.parametrize("seed", SEEDS)
def test_every_task_ends_terminal(seed: int) -> None:
    plan, _, result = _run(seed)
    assert {t.task_id for t in result.tasks} == {e.task_id for e in plan.entries}
    assert all(t.outcome in OUTCOMES for t in result.tasks)
    assert all(t.end >= t.start for t in result.tasks)


@pytest.mark.parametrize("seed", SEEDS)
def test_an_idle_class_with_ready_work_always_starts_some(seed: int) -> None:
    plan, _, result = _run(seed)
    done = {t.task_id: t for t in result.tasks}
    moments = sorted({0.0, *(t.end for t in result.tasks), *(t.start for t in result.tasks)})
    for name in {t.worker_class for t in result.tasks}:
        mine = [t for t in result.tasks if t.worker_class == name]
        ran = [t for t in mine if t.worker is not None]
        first_worker = min((t.start for t in ran), default=None)
        for moment in moments:
            if first_worker is None or moment < first_worker:
                continue
            busy = any(t.start <= moment < t.end for t in ran)
            waiting = [t for t in ran if t.start > moment and _ready_at(t, plan, done, moment)]
            assert busy or not waiting, (name, moment, [t.task_id for t in waiting])


@pytest.mark.parametrize("seed", SEEDS)
def test_a_task_heavier_than_the_limit_runs_alone(seed: int) -> None:
    plan, settings, result = _run(seed)
    if settings.max_weight is None:
        return
    weights = {e.task_id: int(e.ops["weight"]) for e in plan.entries}  # type: ignore[call-overload]
    ran = [t for t in result.tasks if t.worker is not None and t.end > t.start]
    for heavy in (t for t in ran if weights[t.task_id] > settings.max_weight):
        overlapping = [
            t.task_id
            for t in ran
            if t is not heavy and t.worker_class == heavy.worker_class and t.start < heavy.end and heavy.start < t.end
        ]
        assert overlapping == [], (heavy.task_id, overlapping)
