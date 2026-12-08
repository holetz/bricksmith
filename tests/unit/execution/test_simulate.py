"""Queue dispatch simulation from a recorded run: observation, estimates and the replay, on synthetic run logs."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.errors import ValidationError
from bricksmith.ops.events import RUN_FINISHED, RUN_STARTED, TASK_FINISHED, TASK_STARTED, Event
from bricksmith.ops.runlog import parse_runs
from bricksmith.plan import Plan, PlanEntry, Selection
from bricksmith.runner.simulate import TOLERANCE, Settings, estimates, median_arrival, observe, simulate

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from bricksmith.ops.runlog import RunLog
    from bricksmith.runner.simulate import SimulationResult

T0 = datetime(2026, 1, 5, 8, 0, tzinfo=UTC)


def at(seconds: float) -> str:
    return (T0 + timedelta(seconds=seconds)).isoformat(timespec="milliseconds")


class Recorder:
    """Builds the event lines of one synthetic run."""

    def __init__(self, run_id: str, fingerprint: str = "fp", offset: float = 0.0) -> None:
        self.run_id, self.fingerprint, self.offset = run_id, fingerprint, offset
        self.lines: list[str] = []

    def add(self, kind: str, when: float, **values: Any) -> Recorder:  # noqa: ANN401 - Event keywords
        event = Event(kind, self.run_id, self.fingerprint, time=at(self.offset + when), **values)
        self.lines.append(event.to_json_line())
        return self

    def started(self, when: float = 0.0) -> Recorder:
        return self.add(RUN_STARTED, when, fields={"process": "launcher-1"})

    def task(  # noqa: PLR0913 - one recorded task
        self,
        task_id: str,
        start: float,
        end: float,
        *,
        worker: str = "w1",
        state: str = "succeeded",
        blocked_by: Sequence[str] = (),
    ) -> Recorder:
        if state != "blocked":
            self.add(TASK_STARTED, start, task_id=task_id, attempt=1, fields={"process": worker})
        fields = {"blocked_by": list(blocked_by)} if blocked_by else {}
        return self.add(TASK_FINISHED, end, task_id=task_id, attempt=1, seconds=end - start, state=state, fields=fields)

    def finished(self, when: float, state: str = "succeeded") -> Recorder:
        return self.add(RUN_FINISHED, when, state=state)


def log_of(*recorders: Recorder) -> RunLog:
    return parse_runs([line for r in recorders for line in r.lines])


def test_observe_reads_outcomes_spans_arrivals_and_wall() -> None:
    rec = (
        Recorder("r1").started()
        .task("a", 30, 130, worker="w1")
        .task("b", 45, 95, worker="w2", state="failed")
        .task("c", 95, 95, state="blocked", blocked_by=["b"])
        .finished(140, "failed")
    )  # fmt: skip
    run = log_of(rec).get("r1")
    assert run is not None
    assert run.tasks["a"].process == "w1"
    seen = observe(run)
    assert seen.plan_fingerprint == "fp"
    assert {t: (r.outcome, r.seconds) for t, r in seen.tasks.items()} == {
        "a": ("succeeded", 100.0), "b": ("failed", 50.0), "c": ("blocked", 0.0),
    }  # fmt: skip
    assert seen.arrivals == (30.0, 45.0)
    assert seen.wall_seconds == 140.0


def test_observe_spans_retries_and_falls_back_to_last_task_finish() -> None:
    rec = Recorder("r1").started().task("a", 0, 10)
    rec.add(TASK_STARTED, 20, task_id="a", attempt=2, fields={"process": "w9"})
    rec.add(TASK_FINISHED, 50, task_id="a", attempt=2, seconds=30, state="succeeded")
    run = log_of(rec).get("r1")
    assert run is not None
    seen = observe(run)
    assert seen.tasks["a"].seconds == 50.0
    assert seen.arrivals == (0.0,)  # the first start's process only
    assert seen.wall_seconds == 50.0


def test_observe_leaves_a_running_task_unrecorded() -> None:
    rec = Recorder("r1").started().add(TASK_STARTED, 5, task_id="a", attempt=1, fields={"process": "w1"})
    run = log_of(rec).get("r1")
    assert run is not None
    assert observe(run).tasks == {}


def test_estimates_never_read_the_simulated_run() -> None:
    history = Recorder("old", offset=-3600).started().task("a", 0, 10).task("b", 0, 40).finished(40)
    current = Recorder("now").started().task("a", 0, 500).task("b", 0, 1).finished(500)
    log = log_of(history, current)
    assert estimates(log, "now") == {"a": 10.0, "b": 40.0}
    assert estimates(log, "old") == {"a": 500.0, "b": 1.0}


@pytest.mark.parametrize(("arrivals", "expected"), [((), 0.0), ((10.0,), 10.0), ((10.0, 20.0, 90.0), 20.0)])
def test_median_arrival(arrivals: tuple[float, ...], expected: float) -> None:
    assert median_arrival(arrivals) == expected


def entry(task_id: str, *depends_on: str, ops: Mapping[str, object] | None = None) -> PlanEntry:
    return PlanEntry(task_id, "run", "selected", "root", "task", "x.py", "X", depends_on=depends_on, ops=ops or {})


def plan_of(*entries: PlanEntry) -> Plan:
    return Plan(Selection(), "graph-1", entries)


#: a and b feed c; d stands alone. Estimated seconds: a 100, b 50, c 60, d 30.
GRAPH = plan_of(entry("a"), entry("b"), entry("c", "a", "b"), entry("d"))


def history(plan: Plan, seconds: Mapping[str, float]) -> Recorder:
    rec = Recorder("old", plan.fingerprint, offset=-86400).started()
    for task_id, spent in seconds.items():
        rec.task(task_id, 0, spent)
    return rec.finished(max(seconds.values()))


def replay(plan: Plan, *recorders: Recorder, run_id: str = "now", settings: Settings | None = None) -> SimulationResult:
    log = log_of(*recorders)
    run = log.get(run_id)
    assert run is not None
    return simulate(plan, observe(run), estimates(log, run_id), settings)


def test_a_recorded_two_worker_run_is_reproduced_within_tolerance() -> None:
    old = history(GRAPH, {"a": 100, "b": 50, "c": 60, "d": 30})
    now = (
        Recorder("now", GRAPH.fingerprint).started()
        .task("a", 20, 120, worker="w1").task("b", 35, 85, worker="w2")
        .task("d", 85, 115, worker="w2").task("c", 121, 182, worker="w1")
        .finished(184)
    )  # fmt: skip
    result = replay(GRAPH, old, now)
    assert result.recorded_wall_seconds == 184.0
    assert result.within_tolerance, result.deviation
    assert abs(result.deviation or 0.0) <= TOLERANCE
    starts = {t.task_id: (t.start, t.worker) for t in result.tasks}
    assert starts == {"a": (20.0, 0), "b": (35.0, 1), "d": (85.0, 1), "c": (120.0, 0)}
    (pool,) = result.classes
    assert pool.workers == 2
    assert pool.startup_hours == pytest.approx(55 / 3600)
    assert pool.busy_hours == pytest.approx(241 / 3600)
    assert pool.worker_hours == pytest.approx(2 * result.wall_seconds / 3600)
    assert pool.idle_hours == pytest.approx(pool.worker_hours - pool.startup_hours - pool.busy_hours)
    assert result.cost is None


def test_a_failure_keeps_its_dependents_blocked_as_in_the_queue() -> None:
    plan = plan_of(entry("a"), entry("b"), entry("c", "a", "b"), entry("e", "c"), entry("d"))
    now = (
        Recorder("now", plan.fingerprint).started()
        .task("a", 0, 10, worker="w1").task("b", 0, 5, worker="w2", state="failed")
        .task("c", 5, 5, state="blocked", blocked_by=["b"]).task("e", 5, 5, state="blocked", blocked_by=["c"])
        .task("d", 5, 20, worker="w2")
        .finished(20, "failed")
    )  # fmt: skip
    result = replay(plan, now)
    outcomes = {t.task_id: (t.outcome, t.worker) for t in result.tasks}
    assert outcomes == {
        "a": ("succeeded", 0), "b": ("failed", 1), "c": ("blocked", None), "e": ("blocked", None),
        "d": ("succeeded", 1),
    }  # fmt: skip
    assert result.wall_seconds == 20.0
    assert result.unrecorded == ()


def test_priorities_come_from_estimates_never_from_the_recorded_spans() -> None:
    plan = plan_of(entry("x"), entry("y"))
    old = history(plan, {"x": 100, "y": 10})
    now = Recorder("now", plan.fingerprint).started().task("x", 0, 5).task("y", 5, 505).finished(505)
    first, second = sorted(replay(plan, old, now).tasks, key=lambda t: t.start)
    assert (first.task_id, first.end) == ("x", 5.0)
    assert (second.task_id, second.start, second.end) == ("y", 5.0, 505.0)


def test_cost_and_hours_per_worker_class_with_workers_and_startup_set() -> None:
    plan = plan_of(entry("a"), entry("b", ops={"worker_class": "big"}), entry("c", "a"))
    now = (
        Recorder("now", plan.fingerprint).started()
        .task("a", 10, 1810, worker="w1").task("b", 10, 3610, worker="w2").task("c", 1810, 3610, worker="w1")
        .finished(3610)
    )  # fmt: skip
    settings = Settings(workers={"default": 2}, startup=0.0, rates={"default": 1.0, "big": 4.0})
    result = replay(plan, now, settings=settings)
    assert result.wall_seconds == 3600.0
    usage = {c.worker_class: c for c in result.classes}
    assert (usage["default"].workers, usage["big"].workers) == (2, 1)
    assert usage["default"].worker_hours == pytest.approx(2.0)
    assert usage["default"].busy_hours == pytest.approx(1.0)
    assert usage["default"].idle_hours == pytest.approx(1.0)
    assert usage["default"].cost == pytest.approx(2.0)
    assert usage["big"].cost == pytest.approx(4.0)
    assert result.cost == pytest.approx(6.0)
    assert result.to_dict()["cost"] == pytest.approx(6.0)


def test_an_extra_worker_arrives_at_the_recorded_median() -> None:
    plan = plan_of(entry("a"), entry("b"), entry("c"))
    now = Recorder("now", plan.fingerprint).started().task("a", 40, 140).task("b", 140, 240).task("c", 240, 340)
    result = replay(plan, now.finished(340), settings=Settings(workers={"default": 3}))
    assert sorted(t.start for t in result.tasks) == [40.0, 40.0, 40.0]
    assert result.wall_seconds == 140.0


def test_an_unrecorded_entry_runs_on_its_estimate() -> None:
    plan = plan_of(entry("a"), entry("new", "a"))
    old = history(plan_of(entry("a"), entry("new")), {"a": 10, "new": 30})
    now = Recorder("now", plan.fingerprint).started().task("a", 0, 10).finished(10)
    result = replay(plan, old, now)
    assert result.unrecorded == ("new",)
    assert result.wall_seconds == 40.0


def test_a_run_recorded_from_another_plan_is_refused() -> None:
    now = Recorder("now", "another").started().task("a", 0, 1).finished(1)
    with pytest.raises(ValidationError, match="another plan"):
        replay(GRAPH, now)


@pytest.mark.parametrize(
    "settings",
    [{"workers": {"default": 0}}, {"startup": -1.0}, {"rates": {"default": -1.0}}, {"max_weight": 0}],
)
def test_settings_out_of_range_are_refused(settings: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        Settings(**settings)  # type: ignore[arg-type]


def test_a_bad_worker_class_is_refused() -> None:
    plan = plan_of(entry("a", ops={"worker_class": ""}))
    now = Recorder("now", plan.fingerprint).started().task("a", 0, 1).finished(1)
    with pytest.raises(ValidationError, match="worker_class"):
        replay(plan, now)
