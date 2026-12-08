"""The multi-node worker class: its cost is its nodes, its ceiling is refused below that, other classes keep theirs."""

from __future__ import annotations

import pytest

from bricksmith.dab.spec import ClusterSpec
from bricksmith.errors import ValidationError
from bricksmith.plan import Plan, PlanEntry, Selection
from bricksmith.runner.compute_class import MultiNodeClass, simulation_rates, with_classes
from bricksmith.runner.launcher import ClassPolicy, LauncherSettings, Snapshot, decide
from bricksmith.runner.simulate import Observation, RecordedTask, Settings, simulate

WIDE = MultiNodeClass("wide", executors=4, driver_rate_per_hour=2.0, executor_rate_per_hour=1.5, startup_seconds=60)


def entry(task_id: str, *depends_on: str, worker_class: str = "") -> PlanEntry:
    ops = {"worker_class": worker_class} if worker_class else {}
    return PlanEntry(task_id, "run", "selected", "root", "task", "x.py", "X", depends_on=depends_on, ops=ops)


def cluster(**extra: object) -> ClusterSpec:
    return ClusterSpec("big", "15.4.x", "n2", **extra)  # type: ignore[arg-type]


def test_the_cost_per_hour_is_the_driver_plus_every_executor() -> None:
    assert WIDE.cost_per_hour == pytest.approx(2.0 + 4 * 1.5)
    policy = WIDE.policy()
    assert policy == ClassPolicy(60, 8.0, None, exclusive=True)


def test_a_class_sized_from_a_cluster_takes_its_executors_and_the_autoscale_maximum() -> None:
    fixed = MultiNodeClass.from_cluster(
        "wide", cluster(num_workers=3), driver_rate_per_hour=1, executor_rate_per_hour=1
    )
    assert (fixed.executors, fixed.cost_per_hour) == (3, 4.0)
    scaled = MultiNodeClass.from_cluster(
        "wide", cluster(min_workers=2, max_workers=6), driver_rate_per_hour=1, executor_rate_per_hour=2
    )
    assert (scaled.executors, scaled.cost_per_hour) == (6, 13.0)


def test_a_single_node_cluster_and_a_class_without_executors_are_refused() -> None:
    with pytest.raises(ValidationError, match="single_node and has no executor"):
        MultiNodeClass.from_cluster("wide", cluster(single_node=True), driver_rate_per_hour=1, executor_rate_per_hour=1)
    with pytest.raises(ValidationError, match="at least 1 executor"):
        MultiNodeClass("wide", 0, 1.0, 1.0)
    with pytest.raises(ValidationError, match="rates per hour"):
        MultiNodeClass("wide", 2, -1.0, 1.0)


def test_the_launcher_refuses_a_ceiling_below_the_class_cost() -> None:
    base = LauncherSettings(7.5, {"default": ClassPolicy(0, 1.0)})
    with pytest.raises(ValidationError, match=r"below the cost of one worker of the exclusive class wide \(8.00/h\)"):
        with_classes(base, [WIDE])
    with pytest.raises(ValidationError, match="exclusive class wide"):
        LauncherSettings(7.5, {"wide": WIDE.policy()})
    settings = with_classes(LauncherSettings(8.0, {"default": ClassPolicy(0, 1.0)}), [WIDE])
    assert settings.policy("wide").exclusive
    assert settings.policy("default") == ClassPolicy(0, 1.0)


def test_a_non_exclusive_class_above_the_ceiling_keeps_its_behavior() -> None:
    settings = LauncherSettings(1.0, {"default": ClassPolicy(0, 5.0)})
    plan = (entry("a"),)
    cycle = decide(Snapshot(plan, {}, durations={"a": 600}), settings)
    assert not cycle.starts
    assert [s.task_id for s in cycle.skipped] == ["a"]


def test_a_routed_exclusive_task_starts_a_worker_of_its_class() -> None:
    settings = with_classes(LauncherSettings(20.0, {"default": ClassPolicy(0, 1.0)}), [WIDE])
    entries = (entry("heavy", worker_class="wide"), entry("light"))
    snapshot = Snapshot(entries, {}, durations={"heavy": 3600, "light": 600}, classes={"heavy": "wide"})
    cycle = decide(snapshot, settings)
    assert sorted((s.worker_class, s.task_id) for s in cycle.starts) == [("default", "light"), ("wide", "heavy")]
    assert cycle.cost_after == pytest.approx(9.0)


def test_the_simulator_counts_the_whole_cluster() -> None:
    entries = (entry("heavy", worker_class="wide"), entry("light"))
    plan = Plan(Selection(), "graph-1", entries)
    seconds = {"heavy": 3600.0, "light": 3600.0}
    tasks = {t: RecordedTask(t, "succeeded", s) for t, s in seconds.items()}
    observed = Observation("r1", "", tasks, {}, None)
    rates = simulation_rates({"default": 1.0}, [WIDE])
    assert rates == {"default": 1.0, "wide": 8.0}
    fixed = simulate(plan, observed, seconds, Settings({"default": 1, "wide": 1}, 0.0, rates))
    usage = {c.worker_class: c for c in fixed.classes}
    assert usage["wide"].cost == pytest.approx(8.0)
    assert fixed.peak_cost_per_hour == pytest.approx(9.0)
    launcher = with_classes(LauncherSettings(9.0, {"default": ClassPolicy(0, 1.0)}), [WIDE])
    grown = simulate(plan, observed, seconds, launcher=launcher)
    assert grown.peak_cost_per_hour == pytest.approx(9.0)
    assert {t.task_id: t.worker_class for t in grown.tasks} == {"heavy": "wide", "light": "default"}
