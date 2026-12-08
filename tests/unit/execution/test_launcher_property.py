"""Over seeded random snapshots, the launcher keeps its ceiling, never stops a busy worker and holds only for tasks."""

from __future__ import annotations

import random

import pytest

from bricksmith.plan import PlanEntry
from bricksmith.runner.launcher import ALIVE, STARTING, ClassPolicy, LauncherSettings, Snapshot, WorkerState, decide

SEEDS = range(300)
CLASSES = ("default", "large")


def random_snapshot(rng: random.Random) -> tuple[Snapshot, LauncherSettings]:
    count = rng.randint(1, 12)
    entries = []
    for i in range(count):
        deps = tuple(f"t{j}" for j in range(i) if rng.random() < 0.25)
        entries.append(PlanEntry(f"t{i}", "run", "selected", "root", "task", "x.py", "X", depends_on=deps))
    classes = {e.task_id: rng.choice(CLASSES) for e in entries}
    durations = {e.task_id: rng.uniform(1, 900) for e in entries if rng.random() < 0.9}
    states: dict[str, str] = {}
    for e in entries:
        upstream = [states.get(d, "pending") for d in e.depends_on]
        if all(s in ("succeeded", "skipped") for s in upstream):
            states[e.task_id] = rng.choice(("pending", "claimed", "succeeded", "failed", "suspect"))
        else:
            states[e.task_id] = "pending"
    workers = []
    elapsed = {}
    for e in entries:
        if states[e.task_id] == "claimed":
            workers.append(WorkerState(f"b-{e.task_id}", classes[e.task_id], ALIVE, e.task_id))
            elapsed[e.task_id] = rng.uniform(0, 1200)
    workers += [WorkerState(f"i{i}", rng.choice(CLASSES), ALIVE) for i in range(rng.randint(0, 5))]
    workers += [WorkerState(f"s{i}", rng.choice(CLASSES), STARTING) for i in range(rng.randint(0, 3))]
    policies = {
        name: ClassPolicy(rng.uniform(0, 300), rng.choice((0.0, 0.5, 1.0, 4.0)), rng.choice((None, 2, 6)))
        for name in CLASSES
    }
    ceiling = rng.choice((0.0, 2.0, 5.0, 10.0, 50.0))
    return Snapshot(tuple(entries), states, tuple(workers), elapsed, durations, classes), LauncherSettings(
        ceiling, policies
    )


@pytest.mark.parametrize("seed", SEEDS)
def test_a_cycle_keeps_the_ceiling_and_its_holds_bounded(seed: int) -> None:
    rng = random.Random(seed)  # noqa: S311 - reproducible test data, not secrets
    snapshot, settings = random_snapshot(rng)
    cycle = decide(snapshot, settings)
    ceiling = settings.ceiling_per_hour + 1e-9
    assert cycle.cost_after <= max(cycle.cost_before, ceiling)
    if cycle.cost_before <= ceiling or any(settings.policy(s.worker_class).rate_per_hour for s in cycle.starts):
        assert cycle.cost_after <= ceiling
    by_id = {w.worker_id: w for w in snapshot.workers}
    stopped = {s.worker_id for s in cycle.stops}
    held = {h.worker_id for h in cycle.holds}
    assert not stopped & held
    for worker_id in stopped | held:
        assert by_id[worker_id].state == ALIVE
        assert not by_id[worker_id].task_id
    pending = {t for t, s in snapshot.states.items() if s in ("pending", "suspect")}
    assert len({h.task_id for h in cycle.holds}) == len(cycle.holds)
    assert {h.task_id for h in cycle.holds} <= pending
    assert len(cycle.starts) <= len(pending)
