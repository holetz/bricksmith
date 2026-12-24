"""The neutral execution trace: format, validation, derivation from a run, critical path and progress."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.errors import ValidationError
from bricksmith.ops.events import RUN_FINISHED, RUN_STARTED, TASK_FINISHED, TASK_STARTED, ListSink, RunEvents
from bricksmith.ops.runlog import parse_runs
from bricksmith.ops.trace import DEFAULT_SECONDS, Trace, TraceTask, critical_path, load_trace, progress, remaining_path

if TYPE_CHECKING:
    from pathlib import Path


def _task(tid: str, deps: tuple[str, ...] = (), seconds: float = 10, **extra: Any) -> dict[str, Any]:  # noqa: ANN401
    return {"id": tid, "depends_on": list(deps), "planned_seconds": seconds, **extra}


DAG = {
    "run_id": "r1",
    "source": "queue",
    "started": "2026-01-01T00:00:00+00:00",
    "tasks": [
        _task("a", seconds=10, state="succeeded", actual_start=0, actual_end=12),
        _task("b", ("a",), 50, planned_start=10, state="running", actual_start=15),
        _task("c", ("a",), 5, planned_start=10, state="failed", actual_start=12, actual_end=20, error="boom"),
        _task("d", ("b", "c"), 10, planned_start=60, state="blocked"),
        _task("e", (), 30, state="pending"),
    ],
}


def test_a_trace_round_trips_and_answers_its_critical_path_and_progress(tmp_path: Path) -> None:
    file = tmp_path / "trace.json"
    file.write_text(json.dumps(DAG), encoding="utf-8")
    trace = load_trace(file)
    assert trace.to_dict()["tasks"][1]["depends_on"] == ["a"]
    assert Trace.from_dict(trace.to_dict()) == trace
    assert critical_path(trace) == ["a", "b", "d"]
    assert progress(trace) == {
        "total": 5, "done": 3, "failed": 1, "blocked": 1, "running": 1, "pending": 1, "skipped": 0, "not-run": 0,
    }  # fmt: skip
    b = trace.get("b")
    assert b is not None
    assert (b.planned_end, b.late) == (60, 5)
    assert trace.get("nothing") is None
    assert critical_path(Trace("empty", ())) == []


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"state": "exploded"}, "state must be one of"),
        ({"planned_seconds": -1}, "zero or more"),
        ({"actual_start": 10, "actual_end": 5}, "ends before it starts"),
        ({"depends_on": ["ghost"]}, "depends on unknown ghost"),
        ({"depends_on": "a"}, "must be a list"),
        ({"attempts": -2}, "whole number"),
        ({"id": ""}, "needs an id"),
        ({"planned_start": True}, "number of seconds"),
        ({"planned_from": "a guess"}, "planned_from must be one of"),
    ],
)
def test_validation_refuses_bad_tasks(change: dict[str, Any], message: str) -> None:
    data = {"run_id": "r", "tasks": [{"id": "a"}, {**_task("b"), **change}]}
    with pytest.raises(ValidationError, match=message):
        Trace.from_dict(data)


def test_validation_refuses_bad_traces(tmp_path: Path) -> None:
    with pytest.raises(ValidationError, match="tasks list"):
        Trace.from_dict({"run_id": "r"})
    with pytest.raises(ValidationError, match="run_id is required"):
        Trace.from_dict({"tasks": []})
    with pytest.raises(ValidationError, match="repeated task ids: a"):
        Trace.from_dict({"run_id": "r", "tasks": [{"id": "a"}, {"id": "a"}]})
    with pytest.raises(ValidationError, match="cycle"):
        critical_path(Trace("r", (TraceTask("a", depends_on=("b",)), TraceTask("b", depends_on=("a",)))))
    (tmp_path / "bad.json").write_text("{", encoding="utf-8")
    with pytest.raises(ValidationError, match=r"trace bad\.json"):
        load_trace(tmp_path / "bad.json")


def test_a_trace_derives_from_a_run_log_run() -> None:
    sink = ListSink()
    start = datetime(2026, 1, 1, tzinfo=UTC)
    ticks = iter([0, 0, 20, 21, 30, 31, 32])
    events = RunEvents(sink, "fp", run_id="r1", clock=lambda: start + timedelta(seconds=next(ticks)))
    events.emit(RUN_STARTED, fields={"tasks": 3})
    events.emit(TASK_STARTED, task_id="load", attempt=1)
    events.emit(TASK_FINISHED, task_id="load", attempt=1, state="succeeded", seconds=20.0, targets=("c.s.raw",))
    events.emit(TASK_STARTED, task_id="clean", attempt=1)
    events.emit(TASK_FINISHED, task_id="clean", attempt=1, state="failed", seconds=9.0, error=ValueError("bad"))
    events.emit(TASK_FINISHED, task_id="report", state="blocked", fields={"blocked_by": ["clean"]})
    events.emit(RUN_FINISHED, state="failed")
    run = parse_runs(e.to_json_line() for e in sink.events).runs[0]
    trace = Trace.from_run(run, expected={"load": 15.0}, depends_on={"clean": ["load"]})
    load, clean, report = (trace.get(t) for t in ("load", "clean", "report"))
    assert load is not None
    assert clean is not None
    assert report is not None
    assert (load.planned_start, load.planned_seconds, load.actual_start, load.actual_end) == (0, 15, 0, 20)
    assert load.lane == "c.s"
    assert (load.planned_from, clean.planned_from, report.planned_from) == ("history", "run", "default")
    assert (clean.planned_start, clean.planned_seconds, clean.actual_start, clean.actual_end) == (15, 9, 21, 30)
    assert (clean.state, clean.error) == ("failed", "bad")
    assert report.depends_on == ("clean",)
    assert report.planned_start == 24
    assert report.planned_seconds == DEFAULT_SECONDS
    assert (report.actual_start, report.state) == (None, "blocked")
    assert (trace.state, trace.source) == ("failed", "bricksmith run log")
    assert critical_path(trace) == ["load", "clean", "report"]


def test_a_task_that_never_ran_measures_nothing_and_a_skipped_one_takes_no_time() -> None:
    sink = ListSink()
    events = RunEvents(sink, "fp", run_id="r1")
    events.emit(TASK_FINISHED, task_id="a", state="blocked", seconds=0.0)  # the runner logs 0.0 for these
    events.emit(TASK_FINISHED, task_id="b", state="skipped", seconds=0.0)
    trace = Trace.from_run(parse_runs(e.to_json_line() for e in sink.events).runs[0], expected={"b": 900.0})
    planned = [(t.id, t.planned_seconds, t.planned_from) for t in trace.tasks]
    assert planned == [("a", DEFAULT_SECONDS, "default"), ("b", 0.0, "skip")]
    assert critical_path(trace) == ["a"]
    chain = {"run_id": "r", "tasks": [_task("x"), _task("y", ("x",), 90, state="skipped"), _task("z", ("y",))]}
    assert critical_path(Trace.from_dict(chain)) == ["x", "z"]
    assert critical_path(Trace.from_dict({"run_id": "r", "tasks": [_task("y", state="skipped")]})) == []


def test_a_file_says_which_durations_it_gives() -> None:
    trace = Trace.from_dict({"run_id": "r", "tasks": [_task("x"), {"id": "y"}]})
    assert [(t.planned_seconds, t.planned_from) for t in trace.tasks] == [(10.0, "file"), (60.0, "default")]
    assert TraceTask("z").planned_from == ""
    assert Trace.from_dict(Trace("r", (TraceTask("z"),)).to_dict()).tasks[0].planned_from == ""


def _left(*tasks: dict[str, Any], now: float) -> dict[str, Any]:
    return remaining_path(Trace.from_dict({"run_id": "r", "tasks": list(tasks)}), now).to_dict()


def test_what_is_left_of_the_path_counts_only_the_time_still_to_run() -> None:
    a = _task("a", seconds=10, state="succeeded", actual_start=0, actual_end=12)
    b = _task("b", ("a",), 50, state="running", actual_start=15)
    c, d = _task("c", ("b",), 20), {"id": "d", "depends_on": ["a"]}
    assert _left(a, b, c, d, now=35) == {
        "seconds": 60.0, "tasks": ["d"], "overrun": [], "at_least": False, "defaults": 1, "stopped": 0,
    }  # fmt: skip
    longer = _left(a, b, {**c, "planned_seconds": 40}, d, now=35)
    assert (longer["seconds"], longer["tasks"], longer["defaults"]) == (70.0, ["b", "c"], 0)
    past = _left(a, b, c, now=100)
    assert (past["seconds"], past["tasks"], past["overrun"], past["at_least"]) == (20.0, ["c"], ["b"], True)
    assert _left(a, now=100)["seconds"] == 0.0


def test_a_task_behind_a_failure_is_not_left_to_run() -> None:
    failed = _task("a", seconds=10, state="failed", actual_start=0, actual_end=5)
    found = _left(failed, _task("b", ("a",), 500), _task("c", ("b",), 500), _task("e", (), 30), now=5)
    assert (found["seconds"], found["tasks"], found["stopped"]) == (30.0, ["e"], 2)
    assert _left(now=5) == {"seconds": 0.0, "tasks": [], "overrun": [], "at_least": False, "defaults": 0, "stopped": 0}
