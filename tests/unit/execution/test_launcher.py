"""The elastic launcher's decision: starts on work per worker, holds only for imminent work, under a ceiling."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from bricksmith.errors import ValidationError
from bricksmith.ops.events import Event
from bricksmith.ops.runlog import parse_runs
from bricksmith.plan import PlanEntry
from bricksmith.runner.launcher import (
    ALIVE,
    STARTING,
    ClassPolicy,
    LauncherSettings,
    Snapshot,
    WorkerState,
    decide,
)
from bricksmith.runner.schedule import durations_from_runs

if TYPE_CHECKING:
    from collections.abc import Mapping


def entry(task_id: str, *depends_on: str) -> PlanEntry:
    return PlanEntry(task_id, "run", "selected", "root", "task", "x.py", "X", depends_on=depends_on)


def settings(
    startup: float = 60.0, rate: float = 1.0, ceiling: float = 100.0, most: int | None = None
) -> LauncherSettings:
    return LauncherSettings(ceiling, {"default": ClassPolicy(startup, rate, most)})


def snap(
    entries: tuple[PlanEntry, ...],
    durations: Mapping[str, float],
    *,
    states: Mapping[str, str] | None = None,
    workers: tuple[WorkerState, ...] = (),
    elapsed: Mapping[str, float] | None = None,
) -> Snapshot:
    return Snapshot(entries, states or {}, workers, elapsed or {}, durations)


def idle(*ids: str) -> tuple[WorkerState, ...]:
    return tuple(WorkerState(i, "default", ALIVE) for i in ids)


def test_quick_ready_tasks_start_only_one_worker() -> None:
    quick = tuple(entry(f"q{i}") for i in range(10))
    cycle = decide(snap(quick, {e.task_id: 5.0 for e in quick}), settings(startup=60.0))
    assert len(cycle.starts) == 1
    assert cycle.starts[0].reason.startswith("critical path")


def test_quick_tasks_with_one_idle_worker_start_nothing() -> None:
    quick = tuple(entry(f"q{i}") for i in range(10))
    cycle = decide(snap(quick, {e.task_id: 5.0 for e in quick}, workers=idle("w1")), settings(startup=60.0))
    assert cycle.starts == ()
    assert cycle.stops == ()


def test_long_backlog_starts_while_work_per_worker_exceeds_startup() -> None:
    tasks = tuple(entry(f"t{i}") for i in range(6))
    cycle = decide(snap(tasks, {e.task_id: 100.0 for e in tasks}), settings(startup=60.0))
    # 600s of backlog: 600/1, 600/2 ... 600/6 = 100 > 60 — six workers, one per ready task.
    assert len(cycle.starts) == 6
    assert all(s.reason.startswith(("backlog", "critical")) for s in cycle.starts)


def test_backlog_counts_alive_and_starting_workers_plus_one() -> None:
    tasks = tuple(entry(f"t{i}") for i in range(5))
    busy = (
        WorkerState("b1", "default", ALIVE, "x1"),
        WorkerState("b2", "default", ALIVE, "x2"),
        WorkerState("s1", "default", STARTING),
    )
    durations = {e.task_id: 40.0 for e in tasks} | {"x1": 10.0, "x2": 10.0}
    states = {"x1": "claimed", "x2": "claimed"}
    entries = (*tasks, entry("x1"), entry("x2"))
    cycle = decide(snap(entries, durations, states=states, workers=busy), settings(startup=60.0))
    # s1 covers one ready task; 4 x 40s = 160s over (3 + 1) workers = 40s, not above 60s.
    assert cycle.starts == ()


def test_most_workers_caps_the_starts() -> None:
    tasks = tuple(entry(f"t{i}") for i in range(6))
    cycle = decide(snap(tasks, {e.task_id: 1000.0 for e in tasks}), settings(startup=10.0, most=2))
    assert len(cycle.starts) == 2


def test_one_imminent_task_with_four_idle_workers_holds_one() -> None:
    entries = (entry("a"), entry("b", "a"))
    cycle = decide(
        snap(
            entries, {"a": 100.0, "b": 50.0}, states={"a": "claimed"}, elapsed={"a": 70.0},
            workers=(WorkerState("w0", "default", ALIVE, "a"), *idle("w1", "w2", "w3", "w4")),
        ),
        settings(startup=60.0),
    )  # fmt: skip
    assert [h.worker_id for h in cycle.holds] == ["w1"]
    assert cycle.holds[0].task_id == "b"
    assert cycle.holds[0].seconds == pytest.approx(30.0)
    assert sorted(s.worker_id for s in cycle.stops) == ["w2", "w3", "w4"]


def test_a_busy_worker_finishing_first_covers_the_imminent_task() -> None:
    entries = (entry("a"), entry("c"), entry("b", "a"))
    cycle = decide(
        snap(
            entries, {"a": 100.0, "b": 50.0, "c": 20.0}, states={"a": "claimed", "c": "claimed"},
            elapsed={"a": 70.0, "c": 10.0},
            workers=(WorkerState("w0", "default", ALIVE, "a"), WorkerState("w5", "default", ALIVE, "c"), *idle("w1")),
        ),
        settings(startup=60.0),
    )  # fmt: skip
    assert cycle.holds == ()
    assert [s.worker_id for s in cycle.stops] == ["w1"]


def test_a_dependency_far_from_its_end_holds_nothing() -> None:
    entries = (entry("a"), entry("b", "a"))
    cycle = decide(
        snap(
            entries, {"a": 1000.0, "b": 50.0}, states={"a": "claimed"}, elapsed={"a": 10.0},
            workers=(WorkerState("w0", "default", ALIVE, "a"), *idle("w1")),
        ),
        settings(startup=60.0),
    )  # fmt: skip
    assert cycle.holds == ()
    assert cycle.stops[0].reason == "no ready or imminent work"


def test_a_hold_expires_when_its_dependency_overruns() -> None:
    entries = (entry("a"), entry("b", "a"))
    workers = (WorkerState("w0", "default", ALIVE, "a"), *idle("w1"))

    def at(seconds: float) -> Snapshot:
        return snap(entries, {"a": 100.0, "b": 50.0}, states={"a": "claimed"}, workers=workers, elapsed={"a": seconds})

    held = decide(at(90.0), settings(startup=60.0))
    assert [h.worker_id for h in held.holds] == ["w1"]
    expired = decide(at(130.0), settings(startup=60.0))
    assert expired.holds == ()
    assert expired.stops[0].reason == "hold expired: a overran its estimate"


def test_the_critical_path_bypasses_the_threshold() -> None:
    entries = (entry("long"), entry("tail", "long"), entry("quick"))
    durations = {"long": 20.0, "tail": 400.0, "quick": 5.0}
    cycle = decide(snap(entries, durations, workers=idle("w1")), settings(startup=60.0))
    # w1 takes "long" (the best ranked); "quick" is not critical and 5s is below the startup.
    assert cycle.starts == ()
    alone = decide(snap(entries, durations, states={"quick": "succeeded"}, workers=()), settings(startup=600.0))
    assert [s.task_id for s in alone.starts] == ["long"]
    assert alone.starts[0].reason.startswith("critical path")


def test_a_start_never_takes_the_cost_above_the_ceiling() -> None:
    tasks = tuple(entry(f"t{i}") for i in range(10))
    cycle = decide(snap(tasks, {e.task_id: 1000.0 for e in tasks}, workers=idle("w1")), settings(rate=2.0, ceiling=7.0))
    # w1 already costs 2/h; two more fit in 7/h, a third would make 8/h.
    assert len(cycle.starts) == 2
    assert cycle.cost_after == pytest.approx(6.0)
    assert len(cycle.skipped) == 7
    assert not cycle.over_ceiling


def test_above_the_ceiling_holds_are_released_and_busy_workers_kept() -> None:
    entries = (entry("a"), entry("b", "a"))
    workers = (WorkerState("w0", "default", ALIVE, "a"), *idle("w1"))
    cycle = decide(
        snap(entries, {"a": 100.0, "b": 50.0}, states={"a": "claimed"}, elapsed={"a": 90.0}, workers=workers),
        settings(startup=60.0, rate=3.0, ceiling=2.0),
    )
    assert cycle.holds == ()
    assert [s.worker_id for s in cycle.stops] == ["w1"]
    assert cycle.stops[0].reason.startswith("ceiling")
    assert cycle.over_ceiling
    assert "over the ceiling" in cycle.summary()


def test_failed_dependencies_neither_start_nor_hold() -> None:
    entries = (entry("a"), entry("b", "a"))
    cycle = decide(snap(entries, {"a": 10.0, "b": 500.0}, states={"a": "failed"}, workers=idle("w1")), settings())
    assert cycle.starts == ()
    assert [s.worker_id for s in cycle.stops] == ["w1"]


def test_classes_decide_apart() -> None:
    entries = (entry("small"), entry("big"))
    snapshot = Snapshot(
        entries, {}, idle("w1"), {}, {"small": 30.0, "big": 900.0}, {"small": "default", "big": "large"}
    )
    cycle = decide(
        snapshot, LauncherSettings(100.0, {"default": ClassPolicy(60.0, 1.0), "large": ClassPolicy(60.0, 5.0)})
    )
    assert [(s.worker_class, s.task_id) for s in cycle.starts] == [("large", "big")]
    assert cycle.stops == ()


def test_the_cycle_serializes_every_reason() -> None:
    tasks = tuple(entry(f"t{i}") for i in range(3))
    cycle = decide(snap(tasks, {e.task_id: 500.0 for e in tasks}, workers=idle("w1")), settings())
    data = cycle.to_dict()
    assert {"starts", "holds", "stops", "cost_before", "cost_after", "ceiling", "over_ceiling"} <= set(data)
    assert all(s["reason"] for s in data["starts"])  # type: ignore[union-attr]
    assert cycle.summary().startswith("start 2; hold 0; stop 0")


def test_settings_refuse_values_out_of_range() -> None:
    with pytest.raises(ValidationError):
        ClassPolicy(-1.0)
    with pytest.raises(ValidationError):
        ClassPolicy(1.0, max_workers=0)
    with pytest.raises(ValidationError):
        LauncherSettings(-1.0)
    with pytest.raises(ValidationError):
        WorkerState("w", "default", "gone")


def test_expected_durations_keep_quick_tasks() -> None:
    lines = []
    for run, seconds in (("r1", 2.0), ("r2", 3.0), ("r3", 400.0)):
        for kind, state, value in (("task_started", "", None), ("task_finished", "succeeded", seconds)):
            event = Event(kind, run, "fp", task_id="quick", state=state, seconds=value, time="2026-12-01T00:00:00")
            lines.append(event.to_json_line())
    durations = durations_from_runs(parse_runs(lines))
    # The quick records are kept: the median is 3s, not the long outlier.
    assert durations["quick"] == pytest.approx(3.0)
