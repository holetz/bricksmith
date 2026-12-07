"""Per-task queue ceilings: measured only with enough samples, a floor otherwise, raised on every attempt."""

from __future__ import annotations

import pytest

from bricksmith.errors import ValidationError
from bricksmith.runner.ceiling import CeilingPolicy, TaskCeilings, percentile


def test_one_sample_does_not_produce_a_percentile_ceiling() -> None:
    ceilings = TaskCeilings.from_history({"t": [5000.0]})

    assert ceilings.bases == {}
    assert ceilings.seconds("t", 1) == CeilingPolicy().floor_seconds


def test_enough_samples_give_the_percentile_times_the_factor() -> None:
    history = {"t": [100.0, 120.0, 200.0, 110.0]}

    ceilings = TaskCeilings.from_history(history)

    assert ceilings.seconds("t", 1) == 200.0 * 3.0


def test_a_task_the_log_does_not_know_gets_the_intermediate_floor() -> None:
    policy = CeilingPolicy(floor_seconds=900.0)

    assert TaskCeilings.from_history({}, policy).seconds("unknown", 1) == 900.0


def test_a_short_task_never_gets_a_ceiling_below_the_minimum() -> None:
    ceilings = TaskCeilings.from_history({"t": [0.1, 0.2, 0.1]}, CeilingPolicy(minimum_seconds=30.0))

    assert ceilings.seconds("t", 1) == 30.0


def test_each_new_attempt_gets_a_larger_ceiling() -> None:
    ceilings = TaskCeilings.from_history({"t": [10.0, 10.0, 10.0]}, CeilingPolicy(minimum_seconds=1.0))

    first, second, third = (ceilings.seconds("t", n) for n in (1, 2, 3))

    assert (first, second, third) == (30.0, 60.0, 120.0)


def test_the_floor_escalates_too() -> None:
    ceilings = TaskCeilings(CeilingPolicy(floor_seconds=1800.0, escalation=2.0))

    assert ceilings.seconds("t", 2) == 3600.0


def test_nearest_rank_percentile() -> None:
    samples = [float(n) for n in range(1, 21)]

    assert percentile(samples, 0.95) == 19.0
    assert percentile(samples, 1.0) == 20.0
    assert percentile([7.0], 0.5) == 7.0


@pytest.mark.parametrize(
    "changes",
    [
        {"min_samples": 0},
        {"percentile": 0.0},
        {"percentile": 1.5},
        {"factor": 0.0},
        {"floor_seconds": -1.0},
        {"minimum_seconds": 0.0},
        {"escalation": 0.5},
        {"max_attempts": 0},
        {"stop_grace_seconds": -1.0},
    ],
)
def test_a_policy_that_cannot_bound_a_task_is_refused(changes: dict[str, float]) -> None:
    with pytest.raises(ValidationError):
        CeilingPolicy(**changes)  # type: ignore[arg-type]


def test_attempt_numbers_start_at_one() -> None:
    with pytest.raises(ValidationError):
        TaskCeilings().seconds("t", 0)
