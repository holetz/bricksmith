"""The plan of a logged run: the local plan is used only on the run's own fingerprint, and built once."""

from __future__ import annotations

import json
import os
import threading
import time
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.context import ExecutionContext, resolve_context
from bricksmith.graph.build import load_graph
from bricksmith.ops.events import RUN_FINISHED, RUN_STARTED, TASK_FINISHED, TASK_STARTED, WORKER_STARTED, RunEvents
from bricksmith.ops.runlog import RunLogSink, RunRecord, process_identity, read_runs
from bricksmith.plan.build import build_plan
from bricksmith.portal import runplan
from bricksmith.portal.config import PortalConfig
from bricksmith.portal.panel import Partial, PortalContext
from bricksmith.portal.panels.runs import Runs
from bricksmith.portal.runplan import DIFFERS, MATCHED, MIXED, UNLOOKED, UNREAD, UNRECORDED, Plans
from bricksmith.runner import InMemoryTableIO
from bricksmith.runner.fingerprint import (
    DEFAULT_DIR,
    FileFingerprintStore,
    FingerprintRecorder,
    InputFingerprint,
)
from bricksmith.runner.launcher import ClassPolicy, LauncherSettings, ThreadWorkerPool, run_launcher, stoppable_wait
from bricksmith.runner.queue import MemoryQueueStore, freeze_plan, run_worker
from bricksmith.runner.startup import WorkerStartup
from tests.unit.execution.test_input_guard import FakeInspector

if TYPE_CHECKING:
    from collections.abc import Iterable
    from pathlib import Path

    from bricksmith.plan.model import Plan

START = datetime(2026, 3, 4, 8, 0, tzinfo=UTC)
SOAK, SPROUT, HARVEST, WEIGH = (f"garden.beds.{name}" for name in ("soak", "sprout", "harvest", "weigh"))
#: soak, then sprout and weigh, then harvest after sprout. Sprout is heavy, on a class of its own.
TASKS = """from bricksmith.tasks import Task


class Soak(Task):
    def run(self, ctx):
        ctx.write("soak", 1)


class Sprout(Task):
    ops = {"weight": 3, "worker_class": "large"}

    def run(self, ctx):
        ctx.write("sprout", ctx.read("soak"))


class Harvest(Task):
    def run(self, ctx):
        ctx.write("harvest", ctx.read("sprout"))


class Weigh(Task):
    def run(self, ctx):
        ctx.write("weigh", ctx.read("soak"))
"""


@pytest.fixture(autouse=True)
def runplan_no_target(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the developer's own target out of the plans."""
    monkeypatch.delenv("BRICKSMITH_TARGET", raising=False)


def write_tasks(project: Path, text: str = TASKS) -> Path:
    """Write the tasks of a small project and return their file."""
    file = project / "catalogs" / "garden" / "beds" / "tasks.py"
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(text, encoding="utf-8")
    return file


def plan_of(project: Path, target: str | None = None, **options: Any) -> Plan:  # noqa: ANN401 - build_plan's
    """Return the plan a run of the project has."""
    plan = build_plan(load_graph(project, context=resolve_context(target=target, environ={})), **options)
    assert plan.errors == ()
    return plan


def log_run(  # noqa: PLR0913 - one keyword per part of a run
    project: Path,
    run_id: str,
    fingerprint: str,
    steps: Iterable[tuple[int, str, dict[str, Any]]],
    *,
    start: datetime = START,
    tasks: int = 4,
) -> None:
    """Append one run to the project's log: ``steps`` are seconds after ``start``, the kind and its values."""
    steps = [(0, RUN_STARTED, {"fields": {"tasks": tasks}}), *steps]
    times = iter([start + timedelta(seconds=s) for s, _, _ in steps])
    sink = RunLogSink.for_project(project)
    events = RunEvents(sink, fingerprint, environment="dev", run_id=run_id, clock=lambda: next(times))
    for _, kind, values in steps:
        events.emit(kind, **values)


def began(at: int, task: str, process: str = "") -> tuple[int, str, dict[str, Any]]:
    """Return the step of a task that starts."""
    return at, TASK_STARTED, {"task_id": task, "attempt": 1, "fields": {"process": process} if process else {}}


def ended(at: int, task: str, seconds: float, state: str = "succeeded") -> tuple[int, str, dict[str, Any]]:
    """Return the step of a task that ends."""
    return at, TASK_FINISHED, {"task_id": task, "attempt": 1, "state": state, "seconds": seconds}


#: Weigh takes longer than sprout and harvest together, so the path is soak then weigh.
FULL = [
    began(0, SOAK), ended(100, SOAK, 100.0), began(100, SPROUT), began(100, WEIGH), ended(150, SPROUT, 50.0),
    began(150, HARVEST), ended(170, HARVEST, 20.0), ended(400, WEIGH, 300.0),
    (400, RUN_FINISHED, {"state": "succeeded"}),
]  # fmt: skip


def two_workers(first: str, second: str) -> list[tuple[int, str, dict[str, Any]]]:
    """Return the steps of a whole run on two processes, the first one with a class on record."""
    return [
        (0, WORKER_STARTED, {"fields": {"worker_id": f"{first}-1a2b", "worker_class": "large"}}),
        began(5, SOAK, first), ended(100, SOAK, 95.0), began(110, SPROUT, first), began(115, WEIGH, second),
        ended(170, SPROUT, 60.0), began(200, HARVEST, first), ended(240, HARVEST, 40.0), ended(260, WEIGH, 145.0),
        (262, RUN_FINISHED, {"state": "succeeded"}),
    ]  # fmt: skip


def ctx_of(project: Path, press: str = "") -> PortalContext:
    """Return the panel's context, after a press of Refresh when one is named."""
    return PortalContext(project, PortalConfig(), identity="ana@example.com", role="viewer", extras={"press": press})


def panel_at(seconds: float) -> Runs:
    """Return the panel with its clock ``seconds`` after the start."""
    return Runs(now=lambda: START + timedelta(seconds=seconds))


def test_a_run_with_the_local_plan_gets_its_edges_and_its_path(tmp_path: Path) -> None:
    write_tasks(tmp_path)
    log_run(tmp_path, "g1", plan_of(tmp_path).fingerprint, FULL)
    runs, ctx = panel_at(500), ctx_of(tmp_path)
    before = runs.read_run(ctx, {"run_id": "g1"})
    assert isinstance(before, Partial)  # not kept by the read cache: the plan is still to be looked for
    assert (before["plan"], before["critical_path"]) == ({"state": UNLOOKED, "reason": ""}, None)
    assert {t["planned_start"] for t in before["trace"]["tasks"]} == {None}
    assert runs.read_plan(ctx, {"run_id": "g1"}) == {"run_id": "g1", "state": MATCHED, "reason": ""}
    run = runs.read_run(ctx, {"run_id": "g1"})
    assert run["critical_path"] == [SOAK, WEIGH]
    tasks = {t["id"]: t for t in run["trace"]["tasks"]}
    assert (tasks[HARVEST]["depends_on"], tasks[HARVEST]["planned_start"]) == ([SPROUT], 150.0)
    assert not isinstance(run, Partial)


def test_a_plan_that_changed_after_the_run_leaves_the_path_unknown(tmp_path: Path) -> None:
    file = write_tasks(tmp_path)
    log_run(tmp_path, "g1", plan_of(tmp_path).fingerprint, FULL)
    file.write_text(TASKS.replace('ctx.read("sprout")', 'ctx.read("weigh")'), encoding="utf-8")
    runs, ctx = panel_at(500), ctx_of(tmp_path)
    assert runs.read_plan(ctx, {"run_id": "g1"})["state"] == DIFFERS
    run = runs.read_run(ctx, {"run_id": "g1"})
    assert (run["critical_path"], run["plan"]["state"]) == (None, DIFFERS)
    assert "the tasks changed since" in run["plan"]["reason"]
    assert {t["planned_start"] for t in run["trace"]["tasks"]} == {None}


def test_the_graph_is_built_once_and_only_by_the_plan_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    write_tasks(tmp_path)
    mark = plan_of(tmp_path).fingerprint
    log_run(tmp_path, "g1", mark, FULL)
    log_run(tmp_path, "g2", mark, FULL, start=START + timedelta(hours=1))
    log_run(tmp_path, "other", "another plan", FULL, start=START + timedelta(hours=2))
    built: list[str] = []
    real = runplan._look  # noqa: SLF001 - the one place that builds

    def look(project: Path, record: RunRecord) -> runplan.RunPlan:
        built.append(record.run_id)
        return real(project, record)

    monkeypatch.setattr(runplan, "_look", look)
    runs, ctx = panel_at(500), ctx_of(tmp_path)
    for _ in range(2):  # what the periodic refresh, Home and the bell read
        runs.summary(ctx)
        runs.inbox(ctx)
        runs.read_runs(ctx, {})
        runs.read_run(ctx, {"run_id": "g1"})
    assert built == []
    for name in ("g1", "g2", "g1", "other", "other"):
        runs.read_plan(ctx, {"run_id": name})
    assert built == ["g1", "other"]
    pressed = ctx_of(tmp_path, "press-1")
    assert runs.read_run(pressed, {"run_id": "other"})["plan"]["state"] == UNLOOKED  # a person asked: look again
    assert runs.read_run(pressed, {"run_id": "g1"})["plan"]["state"] == MATCHED  # a fingerprint proves it for good
    runs.read_plan(ctx, {"run_id": "other"})
    assert runs.read_run(pressed, {"run_id": "other"})["plan"]["state"] == DIFFERS  # the same press asks once
    assert built == ["g1", "other", "other"]


def test_a_declared_target_and_the_day_of_the_run_are_tried(tmp_path: Path) -> None:
    write_tasks(tmp_path)
    (tmp_path / "bricksmith.toml").write_text('[targets.dev]\ncatalog_prefix = "dev_"\n', encoding="utf-8")
    log_run(tmp_path, "g1", plan_of(tmp_path, "dev").fingerprint, FULL)
    assert panel_at(500).read_plan(ctx_of(tmp_path), {"run_id": "g1"})["state"] == MATCHED
    monthly = """from bricksmith.tasks import SliceTable


class Ripen(SliceTable):
    schema = {"fruit": "string", "month_end": "date"}
    partition_by = "month_end"
    period = "month_end"

    def build(self, ctx):
        return []
"""
    dated = tmp_path / "dated"
    write_tasks(dated, monthly)
    plan = plan_of(dated, today=date(2026, 3, 4))
    assert plan.selection.today == "2026-03-04"
    log_run(dated, "g1", plan.fingerprint, [], tasks=1)
    assert panel_at(500).read_plan(ctx_of(dated), {"run_id": "g1"})["state"] == MATCHED


def test_a_plan_that_cannot_be_built_or_was_not_recorded_says_so(tmp_path: Path) -> None:
    write_tasks(tmp_path)
    log_run(tmp_path, "bare", "", FULL)
    log_run(tmp_path, "g1", "some plan", FULL)
    runs, ctx = panel_at(500), ctx_of(tmp_path)
    assert runs.read_plan(ctx, {"run_id": "bare"})["state"] == UNRECORDED
    toml = tmp_path / "bricksmith.toml"
    toml.write_text("[targets.dev\n", encoding="utf-8")
    broken = runs.read_plan(ctx, {"run_id": "g1"})
    assert broken["state"] == UNREAD
    assert broken["reason"].startswith(f"{runplan.NOT_SAVED}, and the local plan could not be built: ")
    toml.write_text('[targets.dev]\nschema_prefix = "{user}_"\n', encoding="utf-8")
    partly = Plans().look(tmp_path, RunRecord("g1", "some plan", started=START.isoformat()))
    assert partly.state == UNREAD
    assert partly.reason.startswith(
        f"{runplan.NOT_SAVED}, and not every local plan could be built, and the others are not this run's: "
    )


def test_the_tasks_a_running_run_has_not_started_take_their_place_on_the_path(tmp_path: Path) -> None:
    write_tasks(tmp_path)
    mark = plan_of(tmp_path).fingerprint
    log_run(tmp_path, "g1", mark, FULL, start=START - timedelta(days=1))
    log_run(tmp_path, "g2", mark, [began(0, SOAK)])
    runs, ctx = panel_at(50), ctx_of(tmp_path)
    before = runs.read_run(ctx, {"run_id": "g2"})
    assert (before["progress"]["total"], before["progress"]["pending"], before["unlogged"]) == (4, 3, 3)
    assert runs.summary(ctx).text == "latest g2: running · 0 of 4 tasks ran"
    runs.read_plan(ctx, {"run_id": "g2"})
    run = runs.read_run(ctx, {"run_id": "g2"})
    assert (run["progress"], run["unlogged"]) == (before["progress"], 0)
    assert run["critical_path"] == [SOAK, WEIGH]
    assert runs.summary(ctx).text == "latest g2: running · 0 of 4 tasks ran"


def test_an_ended_run_whose_log_lost_a_task_has_no_path(tmp_path: Path) -> None:
    write_tasks(tmp_path)
    log_run(tmp_path, "g1", plan_of(tmp_path).fingerprint, [s for s in FULL if s[2].get("task_id") != SPROUT])
    found = panel_at(500).read_plan(ctx_of(tmp_path), {"run_id": "g1"})
    assert found["state"] == UNREAD
    assert found["reason"] == "the run log holds nothing about 1 of the tasks this run planned"


def test_a_task_the_plan_skips_is_on_no_path(tmp_path: Path) -> None:
    write_tasks(tmp_path, TASKS.replace("class Weigh(Task):\n", "class Weigh(Task):\n    enabled = False\n\n"))
    log_run(tmp_path, "g1", plan_of(tmp_path).fingerprint, [began(0, SOAK)])
    runs, ctx = panel_at(500), ctx_of(tmp_path)
    assert runs.read_plan(ctx, {"run_id": "g1"})["state"] == MATCHED
    run = runs.read_run(ctx, {"run_id": "g1"})
    assert run["critical_path"] == [SOAK, SPROUT, HARVEST]
    weigh = next(t for t in run["trace"]["tasks"] if t["id"] == WEIGH)
    assert (weigh["state"], weigh["planned_seconds"], weigh["depends_on"]) == ("skipped", 0.0, [])


def test_a_known_plan_gives_sizes_origins_and_what_is_left(tmp_path: Path) -> None:
    write_tasks(tmp_path, TASKS.replace("class Weigh(Task):\n", 'class Weigh(Task):\n    ops = {"weight": 0}\n\n'))
    mark = plan_of(tmp_path).fingerprint
    log_run(tmp_path, "g1", mark, FULL[:-3], start=START - timedelta(days=1))  # weigh never succeeded
    log_run(tmp_path, "g2", mark, [began(0, SOAK)])
    runs, ctx = panel_at(40), ctx_of(tmp_path)
    before = runs.read_run(ctx, {"run_id": "g2"})
    assert (before["remaining"], before["sizes"]) == (None, {})
    runs.read_plan(ctx, {"run_id": "g2"})
    run = runs.read_run(ctx, {"run_id": "g2"})
    assert run["sizes"][SPROUT] == {"weight": 3, "worker_class": "large"}
    assert run["sizes"][SOAK] == {"weight": 1, "worker_class": "default"}
    assert run["sizes"][WEIGH] == {"weight": None, "worker_class": "default"}  # its declared weight is not valid
    origins = {t["id"]: t["planned_from"] for t in run["trace"]["tasks"]}
    assert (origins[SOAK], origins[WEIGH]) == ("history", "default")
    assert run["remaining"]["seconds"] == 60.0 + 50.0 + 60.0  # soak, sprout, and harvest at the default
    assert (run["remaining"]["tasks"], run["remaining"]["defaults"]) == ([SOAK, SPROUT, HARVEST], 1)


def queue_run(project: Path, run_id: str) -> list[dict[str, Any]]:
    """Run the project's plan with a real queue worker, which writes the log; return the events it wrote."""
    plan, store, sink = plan_of(project), MemoryQueueStore(), RunLogSink.for_project(project)
    freeze_plan(plan, store, run_id)
    run_worker(
        plan, store, run_id=run_id, project_root=project, execution=ExecutionContext("dev"),
        table_io=InMemoryTableIO(), events=sink, poll_seconds=0.01, revision="r1",
    )  # fmt: skip
    return [json.loads(line) for line in sink.path.read_text(encoding="utf-8").splitlines()]


def test_a_run_of_queue_workers_gets_its_path_and_its_weights(tmp_path: Path) -> None:
    write_tasks(tmp_path)
    events = queue_run(tmp_path, "q1")
    assert {e["kind"] for e in events} == {TASK_STARTED, TASK_FINISHED}  # no worker starts the run
    runs, ctx = Runs(), ctx_of(tmp_path)
    assert runs.read_plan(ctx, {"run_id": "q1"}) == {"run_id": "q1", "state": MATCHED, "reason": ""}
    run = runs.read_run(ctx, {"run_id": "q1"})
    assert run["critical_path"][0] == SOAK
    assert None not in {t["planned_start"] for t in run["trace"]["tasks"]}
    assert run["sizes"][SPROUT] == {"weight": 3, "worker_class": "large"}


@pytest.mark.parametrize("form", ["a sink", "a RunEvents"])
def test_the_classes_of_real_queue_workers_are_on_their_lane(tmp_path: Path, form: str) -> None:
    """Each class is claimed by a worker of its own; both run in this process, so they share its lane."""
    write_tasks(tmp_path)
    plan, store, tables = plan_of(tmp_path), MemoryQueueStore(), InMemoryTableIO()
    sink = RunLogSink.for_project(tmp_path)
    freeze_plan(plan, store, "q1")

    def worker(name: str) -> None:
        summary = run_worker(
            plan, store, run_id="q1", project_root=tmp_path, execution=ExecutionContext("dev"), table_io=tables,
            worker_class=name, startup=WorkerStartup("from the entrypoint", submitted=1.0), poll_seconds=0.01,
            revision="r1", events=sink if form == "a sink" else RunEvents(sink, plan.fingerprint, run_id="q1"),
        )  # fmt: skip
        assert summary.sink_failures == 0

    threads = [threading.Thread(target=worker, args=(name,), daemon=True) for name in ("default", "large")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    assert not any(thread.is_alive() for thread in threads)

    assert len(sink.path.read_text(encoding="utf-8").splitlines()) == 2 + 2 * 4
    runs, ctx = Runs(), ctx_of(tmp_path)
    assert runs.read_plan(ctx, {"run_id": "q1"})["state"] == MATCHED
    lanes = runs.read_run(ctx, {"run_id": "q1"})["lanes"]
    assert (lanes["unplaced"], lanes["untimed"]) == (0, 0)
    assert [(r["process"], r["worker_class"]) for r in lanes["rows"]] == [(process_identity(), "default, large")]
    assert {t["id"] for t in lanes["rows"][0]["tasks"]} == {SOAK, SPROUT, HARVEST, WEIGH}


def test_a_run_whose_start_line_was_lost_keeps_its_fingerprint_and_environment(tmp_path: Path) -> None:
    write_tasks(tmp_path)
    log_run(tmp_path, "g1", plan_of(tmp_path).fingerprint, FULL)
    log = RunLogSink.for_project(tmp_path).path
    log.write_text("".join(log.read_text(encoding="utf-8").splitlines(keepends=True)[1:]), encoding="utf-8")
    assert panel_at(500).read_plan(ctx_of(tmp_path), {"run_id": "g1"})["state"] == MATCHED
    record = read_runs(log).runs[0]
    assert (record.plan_fingerprint, record.environment) == (plan_of(tmp_path).fingerprint, "dev")


def test_a_run_of_two_plans_has_no_path_and_says_so(tmp_path: Path) -> None:
    write_tasks(tmp_path)
    mark = plan_of(tmp_path).fingerprint
    for fingerprint, step in (("another plan", began(0, SOAK)), (mark, began(100, WEIGH))):
        clock = START + timedelta(seconds=step[0])
        RunEvents(RunLogSink.for_project(tmp_path), fingerprint, run_id="g1", clock=lambda at=clock: at).emit(
            step[1], **step[2]
        )
    log_run(tmp_path, "g0", mark, FULL, start=START - timedelta(days=1))
    runs, ctx = panel_at(500), ctx_of(tmp_path)
    assert runs.read_plan(ctx, {"run_id": "g0"})["state"] == MATCHED  # the plan of one half is known
    assert runs.read_plan(ctx, {"run_id": "g1"})["state"] == MIXED
    run = runs.read_run(ctx, {"run_id": "g1"})
    assert (run["critical_path"], run["sizes"]) == (None, {})
    assert run["plan"]["reason"] == "the run log holds more than one plan fingerprint for this run"


class NoTables:
    """The platform side of a fingerprint: every table is where it was."""

    def fingerprint(self, physical: str) -> InputFingerprint:
        return InputFingerprint(physical, version="1")


def part_run(project: Path, run_id: str) -> Plan:
    """Queue and run sprout with what it needs, as the runner does: the saved record, then the workers' log."""
    plan, store = plan_of(project, roots=[SPROUT]), MemoryQueueStore()
    records = FileFingerprintStore(project / DEFAULT_DIR)
    freeze_plan(plan, store, run_id, fingerprints=FingerprintRecorder(NoTables(), records))
    run_worker(
        plan, store, run_id=run_id, project_root=project, execution=ExecutionContext("dev"),
        table_io=InMemoryTableIO(), events=RunLogSink.for_project(project), poll_seconds=0.01, revision="r1",
    )  # fmt: skip
    return plan


def test_a_run_of_part_of_the_project_gets_its_path_from_its_saved_plan(tmp_path: Path) -> None:
    write_tasks(tmp_path)
    plan = part_run(tmp_path, "part")
    assert [e.task_id for e in plan.entries] == [SOAK, SPROUT]
    runs, ctx = Runs(), ctx_of(tmp_path)
    assert runs.read_plan(ctx, {"run_id": "part"}) == {"run_id": "part", "state": MATCHED, "reason": ""}
    run = runs.read_run(ctx, {"run_id": "part"})
    assert run["critical_path"] == [SOAK, SPROUT]
    assert run["sizes"][SPROUT] == {"weight": 3, "worker_class": "large"}


def _rewritten(record: Path, **values: Any) -> None:  # noqa: ANN401 - the record's fields
    record.write_text(json.dumps({**json.loads(record.read_text(encoding="utf-8")), **values}), encoding="utf-8")


@pytest.mark.parametrize(
    ("damage", "said"),
    [
        (lambda record: record.unlink(), runplan.NOT_SAVED),
        (lambda record: record.write_text("{torn", encoding="utf-8"), runplan.UNREADABLE_RECORD),
        (lambda record: record.write_bytes(b"\xff\xfe"), runplan.UNREADABLE_RECORD),
        (lambda record: _rewritten(record, inputs=7), runplan.UNREADABLE_RECORD),
        (lambda record: _rewritten(record, version=99), runplan.OTHER_VERSION),
        (lambda record: _rewritten(record, plan={"version": 99}), runplan.OTHER_VERSION),
        (lambda record: _rewritten(record, run_id="another"), runplan.OTHER_PLAN),
    ],
)
def test_a_saved_plan_that_cannot_be_used_is_said_and_never_guessed(tmp_path: Path, damage: Any, said: str) -> None:  # noqa: ANN401
    write_tasks(tmp_path)
    part_run(tmp_path, "part")
    damage(tmp_path / DEFAULT_DIR / "part.json")
    runs, ctx = Runs(), ctx_of(tmp_path)
    found = runs.read_plan(ctx, {"run_id": "part"})
    assert found["state"] == DIFFERS
    assert found["reason"].startswith(f"{said}, and no plan of this project has this run's fingerprint")
    run = runs.read_run(ctx, {"run_id": "part"})
    assert (run["critical_path"], run["sizes"]) == (None, {})


def test_a_run_of_the_whole_project_still_gets_the_rebuilt_plan_without_a_usable_record(tmp_path: Path) -> None:
    write_tasks(tmp_path)
    log_run(tmp_path, "g1", plan_of(tmp_path).fingerprint, FULL)
    record = tmp_path / DEFAULT_DIR / "g1.json"
    record.parent.mkdir(parents=True)
    record.write_text("{torn", encoding="utf-8")
    assert panel_at(500).read_plan(ctx_of(tmp_path), {"run_id": "g1"})["state"] == MATCHED


def _floors(project: Path, run_id: str) -> dict[str, tuple[int, bool]]:
    """Return each logged task's attempts and whether they are a floor."""
    run = read_runs(RunLogSink.for_project(project).path).get(run_id)
    assert run is not None
    return {tid: (task.attempts, task.at_least) for tid, task in run.tasks.items()}


def test_the_complete_log_of_a_launched_run_is_not_late(tmp_path: Path) -> None:
    """The launcher logs its first cycle before the worker it starts has logged anything."""
    write_tasks(tmp_path)
    plan, store, sink = plan_of(tmp_path), MemoryQueueStore(), RunLogSink.for_project(tmp_path)
    freeze_plan(plan, store, "q1")
    launched = threading.Event()

    def work(worker_id: str, stopped: threading.Event) -> None:
        assert launched.wait(timeout=30)
        run_worker(
            plan, store, run_id="q1", project_root=tmp_path, execution=ExecutionContext("dev"),
            table_io=InMemoryTableIO(), worker_id=worker_id, events=sink, poll_seconds=0.01,
            wait=stoppable_wait(stopped), revision="r1",
        )  # fmt: skip

    def wait(seconds: float) -> None:
        launched.set()
        time.sleep(seconds)

    pool = ThreadWorkerPool(work)
    settings = LauncherSettings(10.0, default=ClassPolicy(max_workers=1))
    run_launcher(
        plan, store, pool, run_id="q1", settings=settings,
        durations={e.task_id: 1.0 for e in plan.entries}, poll_seconds=0.01, wait=wait, events=sink,
    )  # fmt: skip
    pool.join(30)
    assert pool.errors == []
    lines = sink.path.read_text(encoding="utf-8").splitlines(keepends=True)
    assert json.loads(lines[0])["kind"] == "launcher_cycle"
    assert set(_floors(tmp_path, "q1").values()) == {(1, False)}

    # a cycle tells nothing of what came before it: the next event still says the log starts late
    ends = [line for line in lines if json.loads(line)["kind"] == TASK_FINISHED]
    sink.path.write_text(lines[0] + "".join(ends), encoding="utf-8")
    assert set(_floors(tmp_path, "q1").values()) == {(1, True)}


def test_a_log_that_opens_with_a_task_a_guard_blocked_is_not_late(tmp_path: Path) -> None:
    """A worker without a startup record logs nothing before the end of a task that never starts."""
    write_tasks(tmp_path)
    plan = plan_of(tmp_path, roots=[SPROUT], done=(SOAK,))  # soak counts as done, and its table is not there
    store, sink = MemoryQueueStore(), RunLogSink.for_project(tmp_path)
    freeze_plan(plan, store, "q1")
    run_worker(
        plan, store, run_id="q1", project_root=tmp_path, execution=ExecutionContext("dev"),
        table_io=InMemoryTableIO(), input_inspector=FakeInspector(), events=sink, poll_seconds=0.01, revision="r1",
    )  # fmt: skip
    first = json.loads(sink.path.read_text(encoding="utf-8").splitlines()[0])
    assert (first["kind"], first["state"]) == (TASK_FINISHED, "blocked")
    assert _floors(tmp_path, "q1") == {SPROUT: (0, False)}


@pytest.mark.parametrize("ended_as", ["running", "abandoned"])
@pytest.mark.parametrize("damage", ["starts late", "unreadable line"])
def test_a_planned_task_an_incomplete_log_never_names_has_no_count(tmp_path: Path, ended_as: str, damage: str) -> None:
    write_tasks(tmp_path)
    steps = [began(0, SOAK), ended(10, SOAK, 10.0)]
    if ended_as == "abandoned":
        steps.append((20, RUN_FINISHED, {"state": "abandoned"}))
    log_run(tmp_path, "g1", plan_of(tmp_path).fingerprint, steps)
    log = RunLogSink.for_project(tmp_path).path
    lines = log.read_text(encoding="utf-8").splitlines(keepends=True)
    log.write_text("".join(lines[2:]) if damage == "starts late" else "torn{\n" + "".join(lines), encoding="utf-8")
    runs, ctx = panel_at(50), ctx_of(tmp_path)
    assert runs.read_plan(ctx, {"run_id": "g1"})["state"] == MATCHED
    run = runs.read_run(ctx, {"run_id": "g1"})
    assert run["state"] == ended_as
    attempts = {t["id"]: t["attempts"] for t in run["trace"]["tasks"]}
    assert (attempts[SPROUT], attempts[WEIGH], attempts[HARVEST]) == (0, 0, 0)
    assert {SPROUT, WEIGH, HARVEST} <= set(run["attempts_at_least"])


def test_a_saved_plan_in_a_folder_nobody_may_enter_reads_as_unreadable(tmp_path: Path) -> None:
    write_tasks(tmp_path)
    part_run(tmp_path, "part")
    folder = tmp_path / DEFAULT_DIR
    folder.chmod(0)
    try:
        if os.access(folder / "part.json", os.R_OK):
            pytest.skip("this user reads through file permissions")
        found = Runs().read_plan(ctx_of(tmp_path), {"run_id": "part"})
    finally:
        folder.chmod(0o755)
    assert found["state"] == DIFFERS
    assert found["reason"].startswith(f"{runplan.UNREADABLE_RECORD} (PermissionError), and no plan of this project")


#: An invented secret, in the form a configured address carries one.
SECRET = "https://ana:s3cr3t-token@garden.example/beds"  # noqa: S105 - invented


@pytest.mark.parametrize(
    "damage",
    [
        lambda data: data["inputs"].update(seed={"physical": "seed", "partitions": {"a": SECRET}}),
        lambda data: data["plan"].update(version=SECRET),
        lambda data: data.update(inputs=[[SECRET]]),
    ],
)
def test_a_saved_plan_that_does_not_load_repeats_nothing_of_it(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    damage: Any,  # noqa: ANN401
) -> None:
    write_tasks(tmp_path)
    part_run(tmp_path, "part")
    record = tmp_path / DEFAULT_DIR / "part.json"
    data = json.loads(record.read_text(encoding="utf-8"))
    damage(data)
    record.write_text(json.dumps(data), encoding="utf-8")
    runs, ctx = Runs(), ctx_of(tmp_path)
    found = runs.read_plan(ctx, {"run_id": "part"})
    assert found["state"] == DIFFERS
    assert "s3cr3t" not in caplog.text + json.dumps([found, runs.read_run(ctx, {"run_id": "part"})])
    assert "the saved plan of run part could not be read" in caplog.text
