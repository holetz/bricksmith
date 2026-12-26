"""The ``runs`` panel over a synthetic run log and trace files: history, progress, timeline data, summary and inbox."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest
from starlette.testclient import TestClient

from bricksmith.app.access import Access
from bricksmith.ops.events import RUN_FINISHED, RUN_STARTED, TASK_FINISHED, TASK_STARTED, WORKER_STARTED, RunEvents
from bricksmith.ops.runlog import DEFAULT_PATH, RunLogSink
from bricksmith.portal.config import PortalConfig
from bricksmith.portal.panel import PortalContext, check
from bricksmith.portal.panels.runs import HISTORY, PANEL, TRACES, Runs
from bricksmith.portal.registry import Registry, Unavailable
from bricksmith.portal.server import create_portal
from bricksmith.portal.session import Session

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

HOST = "127.0.0.1:9000"
TOKEN = "k" * 40
BEARER = {"authorization": f"Bearer {TOKEN}"}
START = datetime(2026, 3, 4, 8, 0, tzinfo=UTC)


class Point:
    def __init__(self, value: object) -> None:
        self.name, self.value = "runs", value

    def load(self) -> object:
        return self.value


def _events(sink: RunLogSink, run_id: str, start: datetime, steps: list[tuple[int, str, dict]]) -> None:
    """Emit ``steps`` (seconds after ``start``, kind, values) for one run."""
    times = iter([start + timedelta(seconds=s) for s, _, _ in steps])
    events = RunEvents(sink, "fp", run_id=run_id, clock=lambda: next(times))
    for _, kind, values in steps:
        events.emit(kind, **values)


def write_log(portal_runs_project: Path) -> None:
    """Three runs: an old success (the expected durations), a failure, and a running one with a stuck task."""
    sink = RunLogSink.for_project(portal_runs_project)
    _events(sink, "r1", START - timedelta(days=2), [
        (0, RUN_STARTED, {"fields": {"tasks": 3}}),
        (0, TASK_STARTED, {"task_id": "load", "attempt": 1}),
        (100, TASK_FINISHED, {"task_id": "load", "attempt": 1, "state": "succeeded", "seconds": 100.0}),
        (100, TASK_STARTED, {"task_id": "clean", "attempt": 1}),
        (400, TASK_FINISHED, {"task_id": "clean", "attempt": 1, "state": "succeeded", "seconds": 300.0}),
        (400, RUN_FINISHED, {"state": "succeeded"}),
    ])  # fmt: skip
    _events(sink, "r2", START - timedelta(hours=1), [
        (0, RUN_STARTED, {"fields": {"tasks": 3}}),
        (0, TASK_STARTED, {"task_id": "load", "attempt": 1}),
        (90, TASK_FINISHED, {"task_id": "load", "attempt": 1, "state": "succeeded", "seconds": 90.0}),
        (95, TASK_STARTED, {"task_id": "clean", "attempt": 1}),
        (120, TASK_FINISHED, {"task_id": "clean", "attempt": 1, "state": "failed", "seconds": 25.0,
                              "error": ValueError("bad rows")}),
        (120, TASK_FINISHED, {"task_id": "report", "state": "blocked", "fields": {"blocked_by": ["clean"]}}),
        (121, RUN_FINISHED, {"state": "failed"}),
    ])  # fmt: skip
    _events(sink, "r3", START, [
        (0, RUN_STARTED, {"fields": {"tasks": 2}}),
        (0, TASK_STARTED, {"task_id": "load", "attempt": 1}),
        (80, TASK_FINISHED, {"task_id": "load", "attempt": 1, "state": "succeeded", "seconds": 80.0}),
        (80, TASK_STARTED, {"task_id": "clean", "attempt": 1}),
    ])  # fmt: skip


TRACE = {
    "run_id": "q7", "source": "project queue", "started": "2026-03-04T07:30:00+00:00",
    "tasks": [
        {"id": "a", "lane": "ingest", "planned_seconds": 60, "actual_start": 0, "actual_end": 50, "state": "succeeded"},
        {"id": "b", "lane": "model", "depends_on": ["a"], "planned_start": 60, "planned_seconds": 120,
         "actual_start": 55, "actual_end": 200, "state": "succeeded"},
    ],
}  # fmt: skip


@pytest.fixture
def portal_runs_project(tmp_path: Path) -> Path:
    write_log(tmp_path)
    (tmp_path / TRACES).mkdir(parents=True)
    (tmp_path / TRACES / "q7.json").write_text(json.dumps(TRACE), encoding="utf-8")
    (tmp_path / TRACES / "broken.json").write_text('{"run_id": "x", "tasks": [{"id": "a", "state": "?"}]}', "utf-8")
    return tmp_path


def _ctx(portal_runs_project: Path) -> PortalContext:
    return PortalContext(portal_runs_project, PortalConfig(), identity="ana@example.com", role="viewer")


def _at(hours: float) -> Runs:
    return Runs(now=lambda: START + timedelta(hours=hours))


def test_the_module_panel_keeps_the_contract() -> None:
    assert check(PANEL) is None
    assert (PANEL.id, PANEL.section) == ("runs", "engineering")
    assert PANEL.screen is not None
    assert PANEL.screen.is_file()


def test_history_merges_the_run_log_and_the_traces_and_lists_bad_files(portal_runs_project: Path) -> None:
    found = _at(0.5).read_runs(_ctx(portal_runs_project), {})
    assert [(r["run_id"], r["origin"], r["state"]) for r in found["runs"]] == [
        ("r3", "run log", "running"), ("q7", "trace q7.json", "succeeded"), ("r2", "run log", "failed"),
        ("r1", "run log", "succeeded"),
    ]  # fmt: skip
    assert found["runs"][2]["progress"] == {"total": 3, "done": 3, "failed": 1, "blocked": 1, "running": 0,
                                            "pending": 0, "skipped": 0, "not-run": 0}  # fmt: skip
    assert found["problems"][0]["file"] == "broken.json"
    assert found["problems"][0]["error"] == "it could not be read as a trace"


def test_a_run_has_its_trace_with_expected_durations_critical_path_and_blocks(portal_runs_project: Path) -> None:
    run = _at(0.5).read_run(_ctx(portal_runs_project), {"run_id": "r2"})
    tasks = {t["id"]: t for t in run["trace"]["tasks"]}
    assert (tasks["load"]["planned_seconds"], tasks["load"]["actual_end"]) == (100.0, 90.0)
    assert (tasks["clean"]["planned_start"], tasks["clean"]["planned_seconds"]) == (None, 300.0)
    assert tasks["clean"]["error"] == "bad rows"
    assert tasks["report"]["depends_on"] == ["clean"]
    assert run["critical_path"] is None  # the project holds no plan with this run's fingerprint
    assert run["blocks"] == {"clean": ["report"]}
    assert (run["state"], run["origin"], run["stuck"]) == ("failed", "run log", [])
    assert run["finished"].startswith("2026-03-04T07:02:01")
    assert run["elapsed"] == 121.0  # a finished run's duration, never the time since it started


def test_the_default_run_is_the_latest_and_an_unknown_one_is_404(portal_runs_project: Path) -> None:
    from bricksmith.app.guards import Refused  # noqa: PLC0415

    assert _at(0.5).read_run(_ctx(portal_runs_project), {})["run_id"] == "r3"
    with pytest.raises(Refused, match="no run nothing"):
        _at(0.5).read_run(_ctx(portal_runs_project), {"run_id": "nothing"})


def test_summary_and_inbox_name_failed_runs_and_stuck_tasks(portal_runs_project: Path) -> None:
    early = _at(0.5)
    assert early.read_run(_ctx(portal_runs_project), {})["stuck"] == []
    summary = early.summary(_ctx(portal_runs_project))
    assert (summary.state, summary.waiting) == ("attention", 1)  # the failure; the file nobody could read is a notice
    assert summary.partial
    assert summary.text == "latest r3: running · 1 of 2 tasks ran · 1 trace file could not be read"
    late = _at(3)
    stuck = late.read_run(_ctx(portal_runs_project), {})["stuck"]
    assert stuck == [{"run_id": "r3", "task_id": "clean", "running_seconds": 10720, "expected_seconds": 300.0}]
    items = late.inbox(_ctx(portal_runs_project))
    assert [(i.id, i.kind, i.href) for i in items] == [
        ("run-r2", "failed-run", "#/runs/r2"), ("stuck-r3-clean", "stuck-task", "#/runs/r3"),
        ("unread-runs", "unread", "#/runs"),
    ]  # fmt: skip
    much_later = _at(30)
    assert [i.id for i in much_later.inbox(_ctx(portal_runs_project))] == ["stuck-r3-clean", "unread-runs"]
    [problem] = early.history(portal_runs_project)[1]
    (portal_runs_project / ".bricksmith" / "traces" / problem["file"]).unlink()
    assert not early.summary(_ctx(portal_runs_project)).partial


def _short(sink: RunLogSink, run_id: str, start: datetime, state: str, seconds: int = 60) -> None:
    _events(sink, run_id, start, [
        (0, RUN_STARTED, {}),
        (0, TASK_STARTED, {"task_id": "prune", "attempt": 1}),
        (seconds, TASK_FINISHED, {"task_id": "prune", "attempt": 1, "state": state, "seconds": float(seconds)}),
        (seconds, RUN_FINISHED, {"state": state}),
    ])  # fmt: skip


def test_a_failure_followed_by_a_full_history_still_waits(tmp_path: Path) -> None:
    sink = RunLogSink.for_project(tmp_path)
    _short(sink, "old", START - timedelta(days=3), "failed")
    _short(sink, "bad", START, "failed")
    for n in range(40):
        _short(sink, f"good{n}", START + timedelta(minutes=n + 5), "succeeded")
    late, ctx = _at(2), _ctx(tmp_path)
    assert (late.summary(ctx).state, [i.id for i in late.inbox(ctx)]) == ("attention", ["run-bad"])
    listed = [r["run_id"] for r in late.read_runs(ctx, {})["runs"]]
    assert (len(listed), listed[-1]) == (31, "bad")
    assert late.read_run(ctx, {"run_id": "bad"})["state"] == "failed"


def test_a_failure_counts_by_when_the_run_ended(tmp_path: Path) -> None:
    _short(RunLogSink.for_project(tmp_path), "long", START - timedelta(hours=29), "failed", 28 * 3600)
    (tmp_path / TRACES).mkdir(parents=True)
    tasks = [{"id": "a", "planned_seconds": 60, "actual_start": 0, "actual_end": 28 * 3600, "state": "failed"}]
    trace = {"run_id": "slow", "started": (START - timedelta(hours=29)).isoformat(), "tasks": tasks}
    (tmp_path / TRACES / "slow.json").write_text(json.dumps(trace), encoding="utf-8")
    assert {i.id for i in _at(0).inbox(_ctx(tmp_path))} == {"run-long", "run-slow"}
    assert _at(30).inbox(_ctx(tmp_path)) == []


def test_a_line_that_could_not_be_read_never_leaves_the_panel_ok(tmp_path: Path) -> None:
    sink, ctx = RunLogSink.for_project(tmp_path), _ctx(tmp_path)
    sink.path.parent.mkdir(parents=True)
    sink.path.write_text("not an event\n", encoding="utf-8")
    summary = _at(1).summary(ctx)
    assert (summary.state, summary.waiting) == ("unknown", 0)
    assert summary.text == "no run could be read: 1 run log line could not be read"
    _short(sink, "good", START, "succeeded")
    summary = _at(1).summary(ctx)
    assert summary.state == "unknown"
    assert summary.text == "latest good: succeeded · 1 of 1 tasks ran · 1 run log line could not be read"
    assert _at(1).read_runs(ctx, {})["skipped"] == 1


def test_without_runs_the_panel_says_so_and_does_not_count(tmp_path: Path) -> None:
    summary = Runs().summary(_ctx(tmp_path))
    assert (summary.text, summary.unset, summary.unread, summary.waiting) == ("no run yet", True, False, 0)
    assert (summary.state, summary.reason) == ("unknown", "")  # never ok, and no reason: the screen stays open
    assert Runs().inbox(_ctx(tmp_path)) == []
    assert Runs().read_runs(_ctx(tmp_path), {}) == {"runs": [], "problems": [], "skipped": 0}


def test_a_trace_file_alone_makes_the_panel_count(tmp_path: Path) -> None:
    (tmp_path / TRACES).mkdir(parents=True)
    (tmp_path / TRACES / "q7.json").write_text(json.dumps(TRACE), encoding="utf-8")
    summary = _at(0.5).summary(_ctx(tmp_path))
    assert (summary.state, summary.unset) == ("ok", False)


def _refuse_listing(monkeypatch: pytest.MonkeyPatch, folder: Path) -> None:
    """Make ``folder`` one that cannot be listed (a mode would not stop a test that runs as root)."""
    listed = type(folder).iterdir

    def iterdir(self: Path) -> Iterator[Path]:
        if self == folder:
            raise PermissionError(13, "Permission denied", str(self))
        return listed(self)

    monkeypatch.setattr(type(folder), "iterdir", iterdir)


def test_a_folder_of_traces_that_cannot_be_listed_is_never_no_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / TRACES).mkdir(parents=True)
    _refuse_listing(monkeypatch, tmp_path / TRACES)
    summary = Runs().summary(_ctx(tmp_path))
    assert (summary.state, summary.unset, summary.partial) == ("unknown", False, True)
    assert summary.text == "no run could be read: 1 trace file could not be read"
    [problem] = Runs().read_runs(_ctx(tmp_path), {})["problems"]
    assert problem["file"] == TRACES.as_posix()
    assert problem["error"] == "the folder could not be listed (PermissionError)"


def test_a_log_that_exists_and_is_no_file_is_never_no_run(tmp_path: Path) -> None:
    RunLogSink.for_project(tmp_path).path.mkdir(parents=True)
    registry = Registry([Runs()])
    summary = registry.summary(registry.panels[0], _ctx(tmp_path))
    assert (summary.state, summary.unset, summary.unread) == ("unknown", False, True)


def test_a_finished_latest_run_is_ok_or_running(tmp_path: Path) -> None:
    sink = RunLogSink.for_project(tmp_path)
    _events(sink, "only", START, [(0, RUN_STARTED, {}), (0, TASK_STARTED, {"task_id": "a", "attempt": 1})])
    assert _at(0.1).summary(_ctx(tmp_path)).state == "running"
    _events(sink, "only", START, [(5, TASK_FINISHED, {"task_id": "a", "state": "succeeded", "seconds": 5.0}),
                                  (5, RUN_FINISHED, {"state": "succeeded"})])  # fmt: skip
    assert _at(0.1).summary(_ctx(tmp_path)).state == "ok"


@pytest.fixture
def portal_runs_client(portal_runs_project: Path) -> Iterator[TestClient]:
    registry = Registry.load(builtins=(), plugins=[Point(_at(0.5))])
    app = create_portal(
        registry, project=portal_runs_project, config=PortalConfig(), allowed_hosts=(HOST,), session=Session(TOKEN),
        access=Access(local_author="ana@example.com"),
    )  # fmt: skip
    with TestClient(app, base_url=f"http://{HOST}") as found:
        yield found


def test_the_routes_serve_the_history_one_run_and_the_screen(portal_runs_client: TestClient) -> None:
    assert [r["run_id"] for r in portal_runs_client.get("/api/panels/runs/runs", headers=BEARER).json()["runs"]][
        :2
    ] == ["r3", "q7"]
    run = portal_runs_client.get("/api/panels/runs/run?run_id=q7", headers=BEARER).json()
    assert (run["critical_path"], run["origin"], run["elapsed"]) == (["a", "b"], "trace q7.json", 200.0)
    assert (
        portal_runs_client.get("/api/panels/runs/run", headers=BEARER).json()["elapsed"] == 1800.0
    )  # running: since start
    missing = portal_runs_client.get("/api/panels/runs/run?run_id=zz", headers=BEARER)
    assert (missing.status_code, missing.json()["error"]) == (404, "no run zz")
    assert "export default function RunsScreen" in portal_runs_client.get("/screens/runs.js", headers=BEARER).text
    listed = portal_runs_client.get("/api/panels", headers=BEARER).json()["panels"][0]
    assert listed["cli"].startswith("bricksmith portal panels --panel runs --project ")
    assert listed["source"] == (
        ".bricksmith/runlog/events.jsonl, .bricksmith/traces/*.json and .bricksmith/fingerprints/*.json"
    )


def test_the_summary_counts_no_blocked_skipped_or_not_run_task_as_done(tmp_path: Path) -> None:
    states = ("succeeded", "failed", "blocked", "skipped", "not-run")
    tasks = [{"id": f"t{n}", "planned_seconds": 60, "state": state} for n, state in enumerate(states)]
    (tmp_path / TRACES).mkdir(parents=True)
    trace = {"run_id": "m1", "started": START.isoformat(), "tasks": tasks}
    (tmp_path / TRACES / "m1.json").write_text(json.dumps(trace), encoding="utf-8")
    summary = _at(0.5).summary(_ctx(tmp_path))
    assert summary.text == "latest m1: failed · 2 of 5 tasks ran · 1 failed · 1 blocked"
    [entry] = _at(0.5).read_runs(_ctx(tmp_path), {})["runs"]
    assert (entry["progress"]["skipped"], entry["progress"]["not-run"]) == (1, 1)


def _held(at: int, task: str, process: str) -> tuple[int, str, dict]:
    return at, TASK_STARTED, {"task_id": task, "attempt": 1, "fields": {"process": process}}


def _done(at: int, task: str, state: str = "succeeded") -> tuple[int, str, dict]:
    return at, TASK_FINISHED, {"task_id": task, "attempt": 1, "state": state, "seconds": 1.0}


def test_two_workers_get_a_lane_each_with_their_class_and_idle_time(tmp_path: Path) -> None:
    _events(RunLogSink.for_project(tmp_path), "w2", START, [
        (0, RUN_STARTED, {}),
        (5, WORKER_STARTED, {"fields": {"worker_id": "shed-1-aa", "worker_class": "small"}}),
        _held(10, "a", "shed-1"), _held(20, "b", "shed-2"), _done(40, "a"), _held(70, "c", "shed-1"),
        _done(90, "c", "failed"),
    ])  # fmt: skip
    found = _at(120 / 3600).read_run(_ctx(tmp_path), {})["lanes"]
    assert found == {"unplaced": 0, "untimed": 0, "rows": [
        {"process": "shed-1", "worker_class": "small", "tracks": 1, "idle": 30.0, "tasks": [
            {"id": "a", "state": "succeeded", "start": 10.0, "end": 40.0, "track": 0},
            {"id": "c", "state": "failed", "start": 70.0, "end": 90.0, "track": 0},
        ]},
        {"process": "shed-2", "worker_class": "", "tracks": 1, "idle": 0.0, "tasks": [
            {"id": "b", "state": "running", "start": 20.0, "end": 120.0, "track": 0},
        ]},
    ]}  # fmt: skip


def test_one_worker_that_overlaps_its_tasks_counts_no_idle_time_twice(tmp_path: Path) -> None:
    _events(RunLogSink.for_project(tmp_path), "w1", START, [
        (0, RUN_STARTED, {}), _held(0, "a", "shed-1"), _held(5, "b", "shed-1"), _done(10, "b"), _done(50, "a"),
        _held(60, "c", "shed-1"), _done(80, "c"), (80, RUN_FINISHED, {"state": "succeeded"}),
    ])  # fmt: skip
    [lane] = _at(1).read_run(_ctx(tmp_path), {})["lanes"]["rows"]
    assert (lane["tracks"], lane["idle"]) == (2, 10.0)
    assert [(t["id"], t["track"]) for t in lane["tasks"]] == [("a", 0), ("b", 1), ("c", 0)]


def test_a_task_taken_over_is_on_both_lanes_and_a_task_with_no_process_on_none(tmp_path: Path) -> None:
    _events(RunLogSink.for_project(tmp_path), "w3", START, [
        (0, RUN_STARTED, {}), _held(0, "a", "shed-1"), _held(30, "a", "shed-2"), _done(50, "a"),
        (50, TASK_STARTED, {"task_id": "b", "attempt": 1}), _done(60, "b"),
    ])  # fmt: skip
    found = _at(1).read_run(_ctx(tmp_path), {})["lanes"]
    assert [(r["process"], r["tasks"][0]["state"], r["tasks"][0]["end"]) for r in found["rows"]] == [
        ("shed-1", "taken-over", 30.0), ("shed-2", "succeeded", 50.0),
    ]  # fmt: skip
    assert found["unplaced"] == 1


def test_a_run_with_no_process_and_a_trace_file_have_no_lane(portal_runs_project: Path) -> None:
    panel, ctx = _at(0.5), _ctx(portal_runs_project)
    assert panel.read_run(ctx, {"run_id": "r2"})["lanes"] == {"rows": [], "unplaced": 2, "untimed": 0}
    assert panel.read_run(ctx, {"run_id": "q7"})["lanes"] == {"rows": [], "unplaced": 0, "untimed": 0}


def test_a_task_an_ended_run_left_open_is_not_drawn_as_running(tmp_path: Path) -> None:
    _events(RunLogSink.for_project(tmp_path), "w4", START, [
        (0, RUN_STARTED, {}), _held(0, "a", "shed-1"), (90, RUN_FINISHED, {"state": "abandoned"}),
    ])  # fmt: skip
    [lane] = _at(1).read_run(_ctx(tmp_path), {})["lanes"]["rows"]
    assert lane["tasks"] == [{"id": "a", "state": "no-end", "start": 0.0, "end": 90.0, "track": 0}]


def test_a_wait_after_an_attempt_with_no_end_is_not_counted_as_work(tmp_path: Path) -> None:
    _events(RunLogSink.for_project(tmp_path), "w5", START, [
        (0, RUN_STARTED, {}), _held(0, "b", "shed-1"), _done(10, "b"), _held(20, "a", "shed-1"),
        _held(320, "a", "shed-1"), _done(350, "a"),
    ])  # fmt: skip
    [lane] = _at(1).read_run(_ctx(tmp_path), {})["lanes"]["rows"]
    assert [(t["id"], t["state"], t["start"], t["end"]) for t in lane["tasks"]] == [
        ("b", "succeeded", 0.0, 10.0), ("a", "claimed-again", 20.0, 320.0), ("a", "succeeded", 320.0, 350.0),
    ]  # fmt: skip


def test_a_wait_after_a_logged_timeout_is_idle_time(tmp_path: Path) -> None:
    _events(RunLogSink.for_project(tmp_path), "w6", START, [
        (0, RUN_STARTED, {}), _held(0, "a", "shed-1"), _done(20, "a", "failed"), _held(320, "a", "shed-1"),
        _done(350, "a"),
    ])  # fmt: skip
    [lane] = _at(1).read_run(_ctx(tmp_path), {})["lanes"]["rows"]
    assert (lane["idle"], [t["state"] for t in lane["tasks"]]) == (300.0, ["failed", "succeeded"])


def test_a_task_whose_time_cannot_be_read_is_not_said_to_have_no_worker(tmp_path: Path) -> None:
    _events(RunLogSink.for_project(tmp_path), "w7", START, [
        (0, RUN_STARTED, {}), _held(10, "a", "shed-1"), _done(20, "a"), _held(30, "b", "shed-1"), _done(40, "b"),
        _done(50, "c"),
    ])  # fmt: skip
    log = RunLogSink.for_project(tmp_path).path
    log.write_text(log.read_text(encoding="utf-8").replace("2026-03-04T08:00:30.000+00:00", "half past"), "utf-8")
    found = _at(1).read_run(_ctx(tmp_path), {})["lanes"]
    assert (found["untimed"], found["unplaced"]) == (1, 1)  # b has no start; c ended and its start was never logged
    assert [t["id"] for t in found["rows"][0]["tasks"]] == ["a"]


def _kept(ctx: PortalContext) -> dict[str, Any]:
    kept = ctx.answers.peek("runs", ctx.identity)
    assert kept is not None
    return kept.value


def test_the_day_is_kept_from_the_whole_log_and_the_traces(tmp_path: Path) -> None:
    sink, ctx = RunLogSink.for_project(tmp_path), _ctx(tmp_path)
    for n in range(HISTORY + 10):  # more than the history shows, all of them today
        _short(sink, f"r{n:02}", START + timedelta(minutes=n), "succeeded")
    _short(sink, "old", START - timedelta(days=3), "succeeded")
    (tmp_path / TRACES).mkdir(parents=True)
    (tmp_path / TRACES / "q7.json").write_text(json.dumps(TRACE), encoding="utf-8")
    _at(2).summary(ctx)
    kept = _kept(ctx)
    rows = {r["run_id"]: r for r in kept["runs"]}
    assert len(rows) == HISTORY + 11
    assert "old" not in rows
    assert rows["r00"] == {
        "run_id": "r00", "state": "succeeded", "started": "2026-03-04T08:00:00+00:00",
        "ended": "2026-03-04T08:01:00+00:00", "late": False,
    }  # fmt: skip
    assert rows["q7"]["ended"] == "2026-03-04T07:33:20+00:00"
    assert (kept["untimed"], kept["unread"]) == (0, "")


def test_a_run_with_no_end_no_start_event_or_no_readable_time_is_told_apart(tmp_path: Path) -> None:
    sink, ctx = RunLogSink.for_project(tmp_path), _ctx(tmp_path)
    _events(sink, "open", START - timedelta(days=4), [(0, RUN_STARTED, {})])
    _events(sink, "tail", START, [(0, RUN_FINISHED, {"state": "failed"})])  # the log starts late
    _short(sink, "odd", START, "succeeded")
    text = sink.path.read_text(encoding="utf-8")
    lines = [line.replace("2026-03-04T08:01", "soon") if '"odd"' in line else line for line in text.splitlines()]
    sink.path.write_text("\n".join([*lines, "no event"]) + "\n", encoding="utf-8")
    _at(1).inbox(ctx)
    kept = _kept(ctx)
    rows = {r["run_id"]: r for r in kept["runs"]}
    assert (rows["open"]["state"], rows["open"]["ended"]) == ("running", "")  # however old, it has not ended
    assert (rows["tail"]["late"], rows["open"]["late"]) == (True, False)
    assert rows["odd"]["ended"] == ""
    assert (kept["untimed"], kept["unread"]) == (1, "1 run log line could not be read")


def test_a_log_that_cannot_be_read_is_kept_as_a_failure(tmp_path: Path) -> None:
    (tmp_path / DEFAULT_PATH).mkdir(parents=True)
    ctx = _ctx(tmp_path)
    with pytest.raises(Unavailable, match=r"^the run log could not be read \(IsADirectoryError\)$"):
        _at(1).summary(ctx)
    kept = ctx.answers.peek("runs", ctx.identity)
    assert kept is not None
    assert (kept.value, kept.failed) == (None, True)


@pytest.mark.parametrize("when", ["9999-12-31T23:59:59-05:00", "0001-01-01T00:00:00+05:00"])
def test_a_run_dated_outside_the_calendar_is_untimed_and_the_panel_stays(tmp_path: Path, when: str) -> None:
    sink = RunLogSink.for_project(tmp_path)
    _short(sink, "odd", START, "succeeded")
    text = sink.path.read_text(encoding="utf-8")
    for written in set(re.findall(r"2026-03-04T[0-9:.]+\+00:00", text)):
        text = text.replace(written, when)
    assert when in text
    sink.path.write_text(text, encoding="utf-8")
    _short(sink, "good", START, "succeeded")
    ctx = _ctx(tmp_path)
    assert _at(1).summary(ctx).state == "ok"
    kept = _kept(ctx)
    assert kept["untimed"] == 1
    assert [r["run_id"] for r in kept["runs"] if r["started"]] == ["good"]
