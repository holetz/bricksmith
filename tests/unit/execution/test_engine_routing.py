"""Accelerated-engine routing: the table, the gain rule, the ceiling exception and the simulator comparison."""

from __future__ import annotations

import json

import pytest

from bricksmith.errors import ValidationError
from bricksmith.runner.ceiling import TaskCeilings
from bricksmith.runner.engine_routing import (
    ACCELERATED_CLASS,
    CEILING,
    GAIN,
    NO_GAIN,
    NONE_FINISHES,
    EngineClass,
    Measurement,
    compare,
    decide,
    from_runs,
    measure,
)
from bricksmith.runner.launcher import ClassPolicy, LauncherSettings
from bricksmith.runner.simulate import Observation, RecordedTask
from tests.unit.execution.test_simulate import Recorder, entry, log_of, plan_of

ENGINE = EngineClass(cost_factor=2.0)
RATE = 3.6  # per hour, so 1 second costs 0.001


def test_a_gain_above_the_cost_factor_routes_and_the_table_names_both_durations_and_costs() -> None:
    routing = decide([Measurement("fast", 100, 30), Measurement("slow", 100, 80)], RATE, ENGINE)
    fast, slow = routing.decisions
    assert (fast.route, fast.reason) == (True, GAIN)
    assert (slow.route, slow.reason) == (False, NO_GAIN)
    assert fast.standard_cost == pytest.approx(0.1)
    assert fast.accelerated_cost == pytest.approx(0.06)
    assert slow.accelerated_cost == pytest.approx(0.16)
    assert fast.gain == pytest.approx(100 / 30)
    text = routing.table()
    assert "fast  100  30  0.1000  0.0600  route (gain)" in text
    assert "slow  100  80  0.1000  0.1600  keep (no gain)" in text


def test_a_gain_equal_to_the_cost_factor_is_not_a_gain() -> None:
    routing = decide([Measurement("t", 100, 50)], RATE, ENGINE)
    assert routing.decisions[0].route is False


def test_a_task_on_a_free_class_factor_below_one_routes_when_it_is_not_slower_than_its_cost() -> None:
    cheaper = EngineClass(cost_factor=0.5)
    assert decide([Measurement("t", 100, 150)], RATE, cheaper).decisions[0].route is True


def test_the_ceiling_exception_routes_whatever_the_ratio_and_both_exceeded_proposes_nothing() -> None:
    routing = decide(
        [
            Measurement("stuck", 900, 899, standard_exceeded=True),
            Measurement("hopeless", 900, 900, standard_exceeded=True, accelerated_exceeded=True),
            Measurement("late", 100, 10, accelerated_exceeded=True),
        ],
        RATE,
        ENGINE,
    )
    stuck, hopeless, late = routing.decisions
    assert (stuck.route, stuck.reason) == (True, CEILING)
    assert (hopeless.route, hopeless.reason) == (False, NONE_FINISHES)
    assert late.route is False
    assert routing.routed == ("stuck",)


def test_the_routing_is_a_declaration_never_a_change() -> None:
    routing = decide([Measurement("a", 100, 10), Measurement("b", 10, 10)], RATE, ENGINE)
    assert routing.ops_lines() == {"a": f'ops = {{"worker_class": "{ACCELERATED_CLASS}"}}'}
    proposal = json.loads(routing.to_json())
    assert proposal["routed"] == ["a"]
    assert proposal["cost_factor"] == 2.0
    assert proposal["version"] == 1


def test_a_factor_that_is_not_positive_and_an_empty_measurement_are_refused() -> None:
    with pytest.raises(ValidationError, match="cost factor"):
        EngineClass(cost_factor=0)
    with pytest.raises(ValidationError, match="nothing was measured"):
        decide([], RATE, ENGINE)
    with pytest.raises(ValidationError, match="at least 0"):
        Measurement("t", -1, 1)


def test_measure_runs_the_slice_on_both_classes_and_stops_at_the_limit() -> None:
    entries = [entry("a"), entry("b"), entry("c")]
    calls: list[tuple[str, str]] = []

    def execute(item, class_name):  # type: ignore[no-untyped-def]  # noqa: ANN001, ANN202
        calls.append((item.task_id, class_name))
        return 100.0 if class_name == "default" else 20.0

    found = measure(entries, execute, engine=ENGINE, limit=2)
    assert [m.task_id for m in found] == ["a", "b"]
    assert calls == [("a", "default"), ("a", "accelerated"), ("b", "default"), ("b", "accelerated")]
    with pytest.raises(ValidationError, match="empty"):
        measure([], execute)
    with pytest.raises(ValidationError, match="at least 1"):
        measure(entries, execute, limit=0)


def test_measure_marks_a_run_beyond_the_tasks_ceiling() -> None:
    ceilings = TaskCeilings(bases={"a": 50.0})
    found = measure([entry("a")], lambda _e, c: 90.0 if c == "default" else 40.0, ceilings=ceilings)
    assert (found[0].standard_exceeded, found[0].accelerated_exceeded) == (True, False)


def test_from_runs_pairs_the_tasks_that_succeeded_in_both_runs_and_says_why_it_left_the_others() -> None:
    standard = (
        Recorder("std").started().task("a", 0, 100).task("b", 0, 60, state="failed").task("c", 0, 5).finished(100)
    )
    accelerated = Recorder("acc").started().task("a", 0, 30).task("b", 0, 20).finished(30)
    found, skipped = from_runs(log_of(standard, accelerated), "std", "acc")
    assert [(m.task_id, m.standard_seconds, m.accelerated_seconds) for m in found] == [("a", 100.0, 30.0)]
    assert set(skipped) == {"b", "c"}
    assert "accelerated" in skipped["c"]
    with pytest.raises(ValidationError, match="no run nope"):
        from_runs(log_of(standard), "std", "nope")


def test_the_simulator_with_the_routing_costs_no_more_than_without() -> None:
    plan = plan_of(*(entry(f"t{i}") for i in range(6)), entry("end", *(f"t{i}" for i in range(6))))
    seconds = {e.task_id: 600.0 for e in plan.entries}
    observed = Observation("r", "", {t: RecordedTask(t, "succeeded", s) for t, s in seconds.items()}, {}, None)
    launcher = LauncherSettings(100.0, {"default": ClassPolicy(60.0, 3.0, 3)})
    measurements = [Measurement(f"t{i}", 600, 150) for i in range(6)] + [Measurement("end", 600, 590)]
    routing = decide(measurements, 3.0, EngineClass(cost_factor=2.0))
    assert routing.routed == tuple(f"t{i}" for i in range(6))
    result = compare(plan, observed, seconds, routing, launcher)
    assert result.without.cost is not None
    assert result.with_routing.cost is not None
    assert result.with_routing.cost <= result.without.cost
    assert result.no_more_costly
    assert {t.worker_class for t in result.with_routing.tasks} == {"accelerated", "default"}
    assert result.with_routing.wall_seconds < result.without.wall_seconds
    assert json.loads(json.dumps(result.to_dict()))["no_more_costly"] is True


def test_compare_leaves_the_plan_and_the_observation_it_was_given_untouched() -> None:
    plan = plan_of(entry("a"))
    observed = Observation("r", "", {"a": RecordedTask("a", "succeeded", 600.0)}, {}, None)
    routing = decide([Measurement("a", 600, 100)], 3.0, ENGINE)
    compare(plan, observed, {"a": 600.0}, routing, LauncherSettings(50.0, {"default": ClassPolicy(0.0, 3.0, 1)}))
    assert plan.entries[0].ops == {}
    assert observed.tasks["a"].seconds == 600.0
