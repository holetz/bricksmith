"""Per-task Spark metrics on a classic local Spark session: concurrent tasks never mix their job groups.

Needs classic pyspark and Java (no kernel JAR): ``uv run --isolated --with pyspark==4.0.1 pytest
tests/jvm/test_spark_metrics.py -q``. The session runs with the UI on, which the metrics read through its REST API.
"""
# ruff: noqa: ANN401 - Spark objects are untyped here

from __future__ import annotations

import shutil
import textwrap
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.context import ExecutionContext
from bricksmith.graph import load_graph
from bricksmith.plan import build_plan
from bricksmith.runner import InMemoryTableIO, run_plan
from bricksmith.runner.loader import load_task_class
from bricksmith.runner.metrics import SparkMetrics

if TYPE_CHECKING:
    from collections.abc import Iterator

    from bricksmith.runner.context import TaskContext
    from bricksmith.tasks import Task

CTX = ExecutionContext(environment="test", parameters={})
TASK = """from bricksmith.tasks import Task

class {cls}(Task):
    outputs = '{name}_t'

    def run(self, ctx):
        ctx.write('{name}_t', 1)
"""


@pytest.fixture(scope="module")
def spark_metrics_spark() -> Iterator[Any]:
    pyspark = pytest.importorskip("pyspark")
    if not (Path(pyspark.__file__).parent / "jars").is_dir():
        pytest.skip("classic pyspark is not installed (run with uv run --isolated --with pyspark==4.0.1)")
    if shutil.which("java") is None:
        pytest.skip("java is not on PATH")
    from pyspark.sql import SparkSession  # noqa: PLC0415  # pyright: ignore[reportMissingImports]

    session = (
        SparkSession.builder.master("local[4]")
        .appName("bricksmith-spark-metrics")
        .config("spark.ui.enabled", "true")
        .config("spark.ui.port", "0")
        .config("spark.sql.shuffle.partitions", "4")
        .getOrCreate()
    )
    if not session.sparkContext.uiWebUrl:
        pytest.skip("another module's session runs without the Spark UI")
    session.sparkContext.setLogLevel("ERROR")
    yield session
    session.stop()


def workload(spark_metrics_spark: Any, name: str) -> None:
    from pyspark.sql import functions as f  # noqa: PLC0415  # pyright: ignore[reportMissingImports]

    frame = spark_metrics_spark.range(0, 200_000, numPartitions=4)
    if name == "shuffled":
        frame.groupBy((f.col("id") % 10).alias("k")).count().collect()
    else:
        frame.filter("id % 1000 = 0").collect()  # a narrow scan: no exchange


def test_concurrent_tasks_get_their_own_jobs_and_stages(spark_metrics_spark: Any, tmp_path: Path) -> None:
    root = tmp_path / "p"
    for name in ("shuffled", "scanned"):
        path = root / "catalogs" / "main" / "flow" / f"{name}.py"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(TASK.format(cls=name.title(), name=name)), encoding="utf-8")
    barrier = threading.Barrier(2)

    def load(project: Path, path: str, cls: str) -> type[Task]:
        base = load_task_class(project, path, cls)

        class Spark(base):  # type: ignore[valid-type, misc]
            def run(self, ctx: TaskContext) -> None:
                barrier.wait(timeout=60)
                workload(spark_metrics_spark, cls.lower())
                super().run(ctx)

        return Spark

    plan = build_plan(load_graph(root, context=CTX))
    report = run_plan(
        plan, project_root=root, execution=CTX, table_io=InMemoryTableIO(), concurrency=2, loader=load,
        run_id="jvm", revision="r", spark_metrics=SparkMetrics(spark_metrics_spark),
    )  # fmt: skip
    assert report.ok, report.to_json()
    rows = {r.task_id: r.spark for r in report.results}
    shuffled, scanned = rows["main.flow.shuffled"], rows["main.flow.scanned"]
    assert shuffled is not None
    assert scanned is not None
    assert shuffled["available"]
    assert scanned["available"], (shuffled, scanned)
    assert shuffled["job_group"] != scanned["job_group"]
    assert shuffled["shuffle_write_bytes"] > 0, shuffled
    assert shuffled["shuffle_read_bytes"] > 0, shuffled
    assert shuffled["stages"] >= 2, shuffled
    assert scanned["shuffle_write_bytes"] == 0, scanned
    assert scanned["shuffle_read_bytes"] == 0, scanned
    assert scanned["jobs"] >= 1, scanned
    assert scanned["stages"] >= 1, scanned
    assert shuffled["cpu_seconds"] > 0
    assert scanned["cpu_seconds"] > 0
    # The job group is cleared from the worker threads: a job run now belongs to no task.
    assert spark_metrics_spark.sparkContext.getLocalProperty("spark.jobGroup.id") is None
