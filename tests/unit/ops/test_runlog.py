"""The run log: events appended to a local JSON Lines store (and a Delta mirror), read back as runs."""

from __future__ import annotations

import json
import threading
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest

from bricksmith.errors import ConfigError
from bricksmith.ops.events import (
    RUN_FINISHED,
    RUN_STARTED,
    TASK_FINISHED,
    TASK_RETRY,
    TASK_STARTED,
    WORKER_STARTED,
    JsonLinesSink,
    RunEvents,
)
from bricksmith.ops.runlog import DEFAULT_PATH, DeltaEvents, RunLogSink, Stint, parse_runs, read_runs

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from pathlib import Path


def _clock(start: datetime) -> Callable[[], datetime]:
    ticks = iter(range(10_000))
    return lambda: start + timedelta(seconds=next(ticks))


def _run(sink: object, run_id: str, start: datetime, *, finish: bool = True) -> None:
    """A synthetic run: a retried success, a failure, two blocked descendants and a skip."""
    events = RunEvents(sink, "fp1", environment="dev", run_id=run_id, clock=_clock(start))  # type: ignore[arg-type]
    events.emit(RUN_STARTED, fields={"tasks": 6, "concurrency": 2})
    events.emit(TASK_STARTED, task_id="extract", attempt=1)
    events.emit(TASK_RETRY, task_id="extract", attempt=2)
    events.emit(TASK_FINISHED, task_id="extract", attempt=2, state="succeeded", seconds=2.0, targets=("c.s.raw",))
    events.emit(TASK_STARTED, task_id="clean", attempt=1)
    events.emit(TASK_FINISHED, task_id="clean", attempt=1, state="failed", seconds=1.0,
                error=ValueError("bad row"), fields={"blocked_by": [], "reason": ""})  # fmt: skip
    events.emit(TASK_FINISHED, task_id="join", state="blocked", fields={"blocked_by": ["clean"]})
    events.emit(TASK_FINISHED, task_id="report", state="blocked", fields={"blocked_by": ["join"]})
    events.emit(TASK_FINISHED, task_id="old", state="skipped")
    if finish:
        events.emit(RUN_FINISHED, state="failed")
    else:
        events.emit(TASK_STARTED, task_id="slow", attempt=1)


def test_the_sink_appends_one_line_per_event_and_the_reader_rebuilds_the_run(tmp_path: Path) -> None:
    sink = RunLogSink.for_project(tmp_path)
    assert sink.path == tmp_path / DEFAULT_PATH
    _run(sink, "r1", datetime(2026, 1, 1, tzinfo=UTC))
    lines = sink.path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 10
    assert all(json.loads(line)["run_id"] == "r1" for line in lines)
    log = read_runs(sink.path)
    assert log.skipped == 0
    run = log.get("r1")
    assert run is not None
    assert (run.state, run.environment, run.plan_fingerprint) == ("failed", "dev", "fp1")
    assert run.started.startswith("2026-01-01T00:00:00")
    assert run.finished.startswith("2026-01-01T00:00:09")
    extract = run.tasks["extract"]
    assert (extract.state, extract.attempts, extract.seconds, extract.targets) == ("succeeded", 2, 2.0, ("c.s.raw",))
    assert extract.started.startswith("2026-01-01T00:00:01")
    assert extract.finished.startswith("2026-01-01T00:00:03")
    assert [t.task_id for t in run.failures] == ["clean"]
    assert run.failures[0].error is not None
    assert run.failures[0].error["class"] == "task_failure"
    assert run.failures[0].blocks == ("join", "report")
    assert run.tasks["join"].blocks == ("report",)
    assert [t.task_id for t in run.blocked] == ["join", "report"]
    assert run.counts() == {"succeeded": 1, "failed": 1, "blocked": 2, "skipped": 1, "total": 6}
    payload = run.payload()
    assert payload["counts"]["total"] == 6
    assert payload["tasks"][1]["blocks"] == ["join", "report"]


def test_an_unfinished_run_is_running_and_runs_come_most_recent_first(tmp_path: Path) -> None:
    sink = RunLogSink(tmp_path / "log.jsonl")
    _run(sink, "old", datetime(2026, 1, 1, tzinfo=UTC))
    _run(sink, "new", datetime(2026, 1, 2, tzinfo=UTC), finish=False)
    log = read_runs(sink.path)
    assert [r.run_id for r in log.runs] == ["new", "old"]
    assert log.runs[0].state == "running"
    assert log.runs[0].tasks["slow"].state == "running"
    assert [r.run_id for r in read_runs(sink.path, limit=1).runs] == ["new"]


def test_lines_that_are_not_events_are_skipped_and_counted(tmp_path: Path) -> None:
    path = tmp_path / "log.jsonl"
    path.write_text('not json\n[1]\n{"kind": "run_started"}\n\n', encoding="utf-8")
    log = read_runs(path)
    assert (log.runs, log.skipped) == ([], 3)
    assert read_runs(tmp_path / "missing.jsonl").runs == []


def test_a_json_lines_sink_stream_is_readable_too() -> None:
    import io  # noqa: PLC0415

    stream = io.StringIO()
    _run(JsonLinesSink(stream), "r9", datetime(2026, 3, 1, tzinfo=UTC))
    assert parse_runs(stream.getvalue().splitlines()).runs[0].state == "failed"


class Sql:
    def __init__(self) -> None:
        self.calls: list[tuple[str, Mapping[str, object] | None]] = []

    def run(self, statement: str, params: Mapping[str, object] | None = None) -> object:
        self.calls.append((statement, params))
        return []


def test_the_delta_mirror_inserts_each_event_with_named_parameters_only(tmp_path: Path) -> None:
    sql = Sql()
    sink = RunLogSink(tmp_path / "log.jsonl", delta=DeltaEvents(sql, "main.ops.run_events"))
    _run(sink, "r1", datetime(2026, 1, 1, tzinfo=UTC))
    assert len(sql.calls) == 10
    statement, params = sql.calls[5]
    assert statement == (
        "INSERT INTO main.ops.run_events (run_id, time, kind, task_id, state, attempt, seconds, payload) "
        "VALUES (:run_id, :time, :kind, :task_id, :state, :attempt, :seconds, :payload)"
    )
    assert params is not None
    assert (params["kind"], params["task_id"], params["state"]) == ("task_finished", "clean", "failed")
    assert json.loads(str(params["payload"]))["error"]["message"] == "bad row"
    assert "bad row" not in statement


@pytest.mark.parametrize("table", ["events", "a.b", "a.b.c; DROP TABLE x", "a.b.c-d", ""])
def test_the_delta_mirror_refuses_a_table_that_is_not_three_plain_identifiers(table: str) -> None:
    with pytest.raises(ConfigError, match=r"catalog\.schema\.table"):
        DeltaEvents(Sql(), table)


def test_concurrent_emitters_never_interleave_lines(tmp_path: Path) -> None:
    sink = RunLogSink(tmp_path / "log.jsonl")
    workers = [
        threading.Thread(target=_run, args=(sink, f"r{n}", datetime(2026, 1, 1 + n, tzinfo=UTC))) for n in range(8)
    ]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join()
    log = read_runs(sink.path)
    assert log.skipped == 0
    assert len(log.runs) == 8
    assert all(r.state == "failed" for r in log.runs)


def test_a_task_keeps_a_stint_per_process_and_a_worker_its_class() -> None:
    import io  # noqa: PLC0415

    stream = io.StringIO()
    events = RunEvents(JsonLinesSink(stream), "fp", run_id="q", clock=_clock(datetime(2026, 1, 1, tzinfo=UTC)))
    events.emit(WORKER_STARTED, fields={"worker_id": "shed-7-ab12", "worker_class": "large"})
    events.emit(TASK_STARTED, task_id="a", attempt=1, fields={"process": "shed-7"})
    events.emit(TASK_STARTED, task_id="a", attempt=2, fields={"process": "shed-7"})  # an attempt more, the same stint
    events.emit(TASK_STARTED, task_id="a", attempt=1, fields={"process": "shed-71"})  # its lease ran out
    events.emit(TASK_FINISHED, task_id="a", attempt=1, state="succeeded", seconds=1.0)
    events.emit(TASK_STARTED, task_id="b", attempt=1)
    run = parse_runs(stream.getvalue().splitlines()).runs[0]
    at = "2026-01-01T00:00:0{}.000+00:00".format
    assert run.tasks["a"].stints == [
        Stint("shed-7", at(1)), Stint("shed-71", at(3), at(4), "succeeded"),
    ]  # fmt: skip
    assert (run.tasks["a"].process, run.tasks["b"].stints) == ("shed-7", [])
    assert (run.worker_classes("shed-7"), run.worker_classes("shed-71"), run.worker_classes("x")) == (["large"], [], [])


def test_a_first_attempt_again_on_the_same_process_opens_a_new_stint() -> None:
    import io  # noqa: PLC0415

    stream = io.StringIO()
    events = RunEvents(JsonLinesSink(stream), "fp", run_id="q", clock=_clock(datetime(2026, 1, 1, tzinfo=UTC)))
    for attempt in (1, 2, 1):  # a retry, then the claim that follows an attempt whose end was never logged
        events.emit(TASK_STARTED, task_id="a", attempt=attempt, fields={"process": "shed-7"})
    events.emit(TASK_FINISHED, task_id="a", attempt=1, state="succeeded", seconds=1.0)
    at = "2026-01-01T00:00:0{}.000+00:00".format
    assert parse_runs(stream.getvalue().splitlines()).runs[0].tasks["a"].stints == [
        Stint("shed-7", at(0)), Stint("shed-7", at(2), at(3), "succeeded"),
    ]  # fmt: skip


def _claims(sink: RunLogSink, *, opened: bool = True) -> None:
    """A queue task claimed twice: each claim counts its own attempts from one."""
    events = RunEvents(sink, "fp1", run_id="q1", clock=_clock(datetime(2026, 1, 1, tzinfo=UTC)))
    if opened:
        events.emit(WORKER_STARTED, fields={"worker_id": "host-1-ab", "worker_class": "large"})
    events.emit(TASK_STARTED, task_id="soak", attempt=1, fields={"process": "host-1"})
    events.emit(TASK_STARTED, task_id="soak", attempt=1, fields={"process": "host-2"})
    events.emit(TASK_RETRY, task_id="soak", attempt=1)
    events.emit(TASK_STARTED, task_id="soak", attempt=2, fields={"process": "host-2"})
    events.emit(TASK_FINISHED, task_id="soak", attempt=2, state="succeeded", seconds=1.0)


def test_attempts_count_the_starts_over_every_claim_of_a_task(tmp_path: Path) -> None:
    sink = RunLogSink.for_project(tmp_path)
    _claims(sink)
    task = read_runs(sink.path).runs[0].tasks["soak"]
    assert (task.attempts, task.at_least) == (3, False)
    assert "attempts_at_least" not in task.payload()


def test_a_queue_log_that_opens_with_a_first_attempt_is_not_late(tmp_path: Path) -> None:
    sink = RunLogSink.for_project(tmp_path)
    _claims(sink, opened=False)
    assert read_runs(sink.path).runs[0].tasks["soak"].at_least is False


def test_attempts_are_a_floor_when_a_line_cannot_be_read(tmp_path: Path) -> None:
    sink = RunLogSink.for_project(tmp_path)
    _claims(sink)
    with sink.path.open("a", encoding="utf-8") as stream:
        stream.write("torn{\n")
    task = read_runs(sink.path).runs[0].tasks["soak"]
    assert (task.attempts, task.at_least, task.payload()["attempts_at_least"]) == (3, True, True)


@pytest.mark.parametrize(("lost", "attempts"), [(3, 2), (4, 2), (5, 2)])
def test_attempts_are_a_floor_when_the_log_starts_late(tmp_path: Path, lost: int, attempts: int) -> None:
    sink = RunLogSink.for_project(tmp_path)
    _claims(sink)
    lines = sink.path.read_text(encoding="utf-8").splitlines(keepends=True)
    sink.path.write_text("".join(lines[lost:]), encoding="utf-8")
    task = read_runs(sink.path).runs[0].tasks["soak"]
    assert (task.attempts, task.at_least) == (attempts, True)
