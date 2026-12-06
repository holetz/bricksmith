"""Per-task Spark resource metrics on a fake SparkContext: job groups per task run, summed stages, degradation."""

from __future__ import annotations

import json
import textwrap
import threading
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

from bricksmith.cli.main import main
from bricksmith.context import ExecutionContext
from bricksmith.errors import EXIT_OK
from bricksmith.graph import load_graph
from bricksmith.ops.events import ListSink
from bricksmith.ops.runlog import parse_runs
from bricksmith.plan import build_plan
from bricksmith.runner import InMemoryTableIO, RetryPolicy, RunReport, run_plan, service
from bricksmith.runner.loader import load_task_class
from bricksmith.runner.metrics import ROW_FIELDS, SparkMetrics, job_group, rows_from_runs
from bricksmith.runner.report import TaskResult

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from pathlib import Path

    import pytest

    from bricksmith.plan import Plan
    from bricksmith.runner.context import TaskContext
    from bricksmith.tasks import Task

CTX = ExecutionContext(environment="test", parameters={})


class FakeContext:
    """A SparkContext stand-in: thread-local job groups, jobs recorded with the group of the thread that ran them."""

    def __init__(self) -> None:
        self.local = threading.local()
        self.lock = threading.Lock()
        self.jobs: dict[int, tuple[str | None, tuple[int, ...]]] = {}
        self.properties: list[tuple[str, object]] = []

    def setJobGroup(self, group: str, description: str, *, interruptOnCancel: bool) -> None:  # noqa: N802, N803
        del description, interruptOnCancel
        self.local.group = group

    def setLocalProperty(self, key: str, value: object) -> None:  # noqa: N802 - Spark API
        self.properties.append((key, value))
        if key == "spark.jobGroup.id":
            self.local.group = value

    def run_job(self, *stage_ids: int) -> None:
        with self.lock:
            self.jobs[len(self.jobs)] = (getattr(self.local, "group", None), stage_ids)

    def statusTracker(self) -> FakeContext:  # noqa: N802 - Spark API
        return self

    def getJobIdsForGroup(self, group: str) -> list[int]:  # noqa: N802 - Spark API
        return [job for job, (owner, _) in self.jobs.items() if owner == group]

    def getJobInfo(self, job: int) -> SimpleNamespace:  # noqa: N802 - Spark API
        return SimpleNamespace(stageIds=list(self.jobs[job][1]))


def stage(status: str = "COMPLETE", **metrics: float) -> dict[str, Any]:
    return {"status": status, **metrics}


class FakeReader:
    def __init__(self, stages: Mapping[int, list[dict[str, Any]]]) -> None:
        self.stages = stages

    def stage_attempts(self, stage_id: int) -> list[dict[str, Any]]:
        return self.stages.get(stage_id, [])


STAGES = {
    1: [stage(executorCpuTime=2_000_000_000, executorRunTime=2500, inputBytes=100, shuffleWriteBytes=40)],
    2: [
        stage("FAILED", executorCpuTime=500_000_000, shuffleReadBytes=10, memoryBytesSpilled=7),
        stage(executorCpuTime=1_000_000_000, shuffleReadBytes=40, diskBytesSpilled=3, outputBytes=9),
    ],
    3: [stage("SKIPPED", inputBytes=999)],
    4: [stage(inputBytes=50, executorRunTime=100)],
}


def metrics(sc: object, stages: Mapping[int, list[dict[str, Any]]] = STAGES) -> SparkMetrics:
    return SparkMetrics(SimpleNamespace(sparkContext=sc), reader=FakeReader(stages))


def test_a_task_run_sums_the_stages_its_group_ran_and_skips_skipped_stages() -> None:
    sc = FakeContext()
    collector = metrics(sc)
    tracking = collector.begin("main.flow.a", "run1")
    sc.run_job(1, 2)
    sc.run_job(3)
    tracking.release()
    sc.run_job(4)  # after the task: no group, not counted
    row = tracking.row(attempts=1, seconds=1.23456)
    assert tuple(row) == ROW_FIELDS
    assert row == {
        "task_id": "main.flow.a", "run_id": "run1", "job_group": "bricksmith-run1-main.flow.a", "attempts": 1,
        "seconds": 1.235, "available": True, "note": "", "cpu_seconds": 3.5, "run_seconds": 2.5,
        "input_bytes": 100, "output_bytes": 9, "shuffle_read_bytes": 50, "shuffle_write_bytes": 40,
        "memory_spill_bytes": 7, "disk_spill_bytes": 3, "jobs": 2, "stages": 2,
    }  # fmt: skip
    assert ("spark.jobGroup.id", None) in sc.properties


def test_job_group_replaces_unsafe_characters() -> None:
    assert job_group("r 1", "main.flow/a b") == "bricksmith-r_1-main.flow_a_b"


def test_no_spark_context_gives_an_unavailable_row_with_the_reason() -> None:
    class Connect:
        @property
        def sparkContext(self) -> object:  # noqa: N802 - Spark API
            msg = "not supported in Spark Connect"
            raise RuntimeError(msg)

    tracking = SparkMetrics(Connect).begin("t", "r")
    tracking.release()
    row = tracking.row(attempts=1, seconds=2.0)
    assert row["available"] is False
    assert "serverless" in row["note"]
    assert "cpu_seconds" not in row


def test_a_reader_failure_never_fails_the_task() -> None:
    class Broken:
        def stage_attempts(self, stage_id: int) -> list[dict[str, Any]]:
            msg = f"stage {stage_id}"
            raise OSError(msg)

    sc = FakeContext()
    tracking = SparkMetrics(SimpleNamespace(sparkContext=sc), reader=Broken()).begin("t", "r")
    sc.run_job(1)
    row = tracking.row(attempts=1, seconds=0.0)
    assert row["available"] is False
    assert "OSError" in row["note"]


def test_disabled_ui_is_reported_as_unavailable() -> None:
    sc = FakeContext()
    sc.uiWebUrl = None  # type: ignore[attr-defined]
    tracking = SparkMetrics(lambda: SimpleNamespace(sparkContext=sc)).begin("t", "r")
    sc.run_job(1)
    row = tracking.row(attempts=1, seconds=0.0)
    assert row["available"] is False
    assert "spark.ui.enabled" in row["note"]


def test_the_result_round_trips_the_spark_row() -> None:
    row = {"task_id": "t", "cpu_seconds": 1.5}
    result = TaskResult("t", "succeeded", spark=row)
    assert result.to_dict()["spark"] == row
    assert TaskResult.from_dict(json.loads(json.dumps(result.to_dict()))) == result
    assert "spark" not in TaskResult("t", "succeeded").to_dict()


# --- run_plan ------------------------------------------------------------------------------------------------------

SC = FakeContext()
BARRIER = threading.Barrier(2)
JOBS = {"heavy": (1, 2), "light": (4,)}
TASK = """from bricksmith.tasks import Task

class {cls}(Task):
    outputs = '{name}_t'

    def run(self, ctx):
        ctx.write('{name}_t', 1)
"""


def project(root: Path, *names: str) -> Path:
    for name in names:
        path = root / "catalogs" / "main" / "flow" / f"{name}.py"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(TASK.format(cls=name.title(), name=name)), encoding="utf-8")
    return root


def loader(fail_first: set[str]) -> Callable[[Path, str, str], type[Task]]:
    """Load the real class and run fake Spark jobs from the worker thread; both tasks overlap through a barrier."""

    waited: set[str] = set()

    def load(root: Path, path: str, cls: str) -> type[Task]:
        base = load_task_class(root, path, cls)
        name = cls.lower()

        class Tracked(base):  # type: ignore[valid-type, misc]
            def run(self, ctx: TaskContext) -> None:
                if name not in waited:
                    waited.add(name)
                    BARRIER.wait(timeout=10)
                SC.run_job(*JOBS[name])
                if name in fail_first:
                    fail_first.discard(name)
                    msg = "transient"
                    raise RuntimeError(msg)
                super().run(ctx)

        return Tracked

    return load


def test_concurrent_tasks_get_separate_rows_on_results_events_and_the_run_log(tmp_path: Path) -> None:
    root = project(tmp_path / "p", "heavy", "light")
    plan = build_plan(load_graph(root, context=CTX))
    sink = ListSink()
    report = run_plan(
        plan, project_root=root, execution=CTX, table_io=InMemoryTableIO(), concurrency=2, events=sink,
        run_id="run7", loader=loader({"light"}), spark_metrics=metrics(SC), revision="r",
        retry=RetryPolicy(max_attempts=2),
    )  # fmt: skip
    assert report.ok
    rows = {r.task_id: r.spark for r in report.results}
    heavy, light = rows["main.flow.heavy"], rows["main.flow.light"]
    assert heavy is not None
    assert light is not None
    assert heavy["job_group"] != light["job_group"]
    assert (heavy["jobs"], heavy["stages"], heavy["shuffle_read_bytes"], heavy["cpu_seconds"]) == (1, 2, 50, 3.5)
    assert (light["jobs"], light["stages"], light["shuffle_read_bytes"], light["input_bytes"]) == (2, 1, 0, 50)
    assert light["attempts"] == 2  # the failed attempt's jobs count in the same row

    log = parse_runs(e.to_json_line() for e in sink.events)
    stored = {row["task_id"]: row for row in rows_from_runs(log)}
    assert stored["main.flow.heavy"]["stages"] == 2
    assert stored["main.flow.light"]["run_id"] == "run7"
    assert stored["main.flow.light"]["seconds"] == log.runs[0].tasks["main.flow.light"].seconds
    assert log.runs[0].tasks["main.flow.heavy"].payload()["spark"] == dict(heavy)
    assert RunReport.from_json(report.to_json()) == report


def test_without_a_collector_nothing_is_recorded(tmp_path: Path) -> None:
    root = project(tmp_path / "p", "solo")
    plan = build_plan(load_graph(root, context=CTX))
    report = run_plan(plan, project_root=root, execution=CTX, table_io=InMemoryTableIO(), revision="r")
    assert report.results[0].spark is None
    assert "spark" not in report.to_dict()["results"][0]  # type: ignore[index]


def test_a_task_that_never_ran_gets_no_row(tmp_path: Path) -> None:
    root = project(tmp_path / "p", "solo")
    plan = build_plan(load_graph(root, context=CTX))

    def broken(*_: object) -> type[Task]:
        msg = "import failed"
        raise ImportError(msg)

    report = run_plan(
        plan, project_root=root, execution=CTX, table_io=InMemoryTableIO(), loader=broken, revision="r",
        spark_metrics=metrics(FakeContext()),
    )  # fmt: skip
    assert report.results[0].attempts == 0
    assert report.results[0].spark is None


# --- run apply -----------------------------------------------------------------------------------------------------


def test_apply_passes_a_collector_only_with_the_flag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = project(tmp_path / "p", "solo")
    plan_file = tmp_path / "plan.json"
    plan_file.write_text(build_plan(load_graph(root, context=CTX)).to_json(), encoding="utf-8")
    seen: list[object] = []

    def fake_apply(plan: Plan, _graph: object, **options: object) -> RunReport:
        seen.append(options["spark_metrics"])
        return RunReport(plan.fingerprint, dry_run=True, concurrency=1, results=())

    monkeypatch.setattr(service, "apply_plan", fake_apply)
    args = ["--json", "run", "apply", "--project", str(root), "--plan", str(plan_file)]
    assert main([*args, "--spark-metrics"]) == EXIT_OK
    assert main(args) == EXIT_OK
    capsys.readouterr()
    assert isinstance(seen[0], SparkMetrics)
    assert seen[1] is None


def test_the_cli_collector_reads_the_session_of_the_table_io() -> None:
    sc = FakeContext()
    tracking = service.spark_metrics_of(SimpleNamespace(spark=SimpleNamespace(sparkContext=sc))).begin("t", "r")  # type: ignore[arg-type]
    assert sc.local.group == "bricksmith-r-t"
    tracking.release()
    without = service.spark_metrics_of(InMemoryTableIO()).begin("t", "r")
    assert without.row(attempts=1, seconds=0.0)["available"] is False
