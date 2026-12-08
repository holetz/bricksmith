"""Queue dispatch simulation from a recorded run: observation, estimates and the replay, on synthetic run logs."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.ops.events import RUN_FINISHED, RUN_STARTED, TASK_FINISHED, TASK_STARTED, Event
from bricksmith.ops.runlog import parse_runs
from bricksmith.runner.simulate import estimates, median_arrival, observe

if TYPE_CHECKING:
    from collections.abc import Sequence

    from bricksmith.ops.runlog import RunLog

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
