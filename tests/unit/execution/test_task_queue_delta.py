"""The durable task queue in a Delta table on local Spark, shared by separate worker processes.

Each worker is its own Python process with its own local Spark session and Delta (``delta-spark``), all on one
path-based Delta table. Tasks append a marker line per execution to ``runs.log``, so the test counts executions.
Skipped where pyspark with its jars, delta-spark or Java is missing; ``scripts/local_spark_check.py`` runs it with the
skip turned into a failure: ``uv run --isolated --with pyspark==4.0.1 --with delta-spark==4.0.0 pytest
tests/unit/execution/test_task_queue_delta.py -q -rs``. The first session downloads the Delta jars once.
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import signal
import subprocess
import sys
import textwrap
import time
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Mapping

WORKER = textwrap.dedent(
    """
    import json
    import sys
    import time
    from pathlib import Path

    from delta import configure_spark_with_delta_pip
    from pyspark.sql import SparkSession

    from bricksmith.context import ExecutionContext
    from bricksmith.graph import load_graph
    from bricksmith.plan import build_plan
    from bricksmith.runner import InMemoryTableIO
    from bricksmith.runner.queue import freeze_plan, queue_report, run_worker
    from bricksmith.runner.queue_delta import DeltaQueueStore, SparkStatements

    mode, root, table = sys.argv[1], Path(sys.argv[2]), sys.argv[3]
    builder = (
        SparkSession.builder.master("local[1]")
        .appName("bricksmith-queue-" + mode)
        .config("spark.ui.enabled", "false")
        .config("spark.sql.shuffle.partitions", "1")
        .config("spark.sql.extensions", "io.delta.sql.DeltaSparkSessionExtension")
        .config("spark.sql.catalog.spark_catalog", "org.apache.spark.sql.delta.catalog.DeltaCatalog")
    )
    for attempt in range(3):  # the gateway can exit or Ivy fail to resolve at start; retry only those errors
        try:
            spark = configure_spark_with_delta_pip(builder).getOrCreate()
            break
        except Exception as error:
            transient = "JAVA_GATEWAY_EXITED" in str(error) or "unresolved dependency" in str(error)
            if not transient or attempt == 2:
                raise
            time.sleep(2 * (attempt + 1))
    spark.sparkContext.setLogLevel("ERROR")
    context = ExecutionContext(environment="test", parameters={})
    plan = build_plan(load_graph(root, context=context))
    store = DeltaQueueStore(SparkStatements(spark), table)
    if mode == "freeze":
        freeze_plan(plan, store, "run-1")
    elif mode == "work":
        tables = InMemoryTableIO({t.physical: 1 for e in plan.entries for t in e.targets})
        summary = run_worker(
            plan, store, run_id="run-1", project_root=root, execution=context, table_io=tables,
            worker_id=sys.argv[4], lease_seconds=float(sys.argv[5]), poll_seconds=0.5, revision="test",
        )
        print("SUMMARY " + json.dumps({"ran": list(summary.ran), "lost": list(summary.lost)}))
    rows = [
        {"task": r.task_id, "state": r.state, "owner": r.owner, "claims": r.claims} for r in store.rows("run-1")
    ]
    report = queue_report(plan, store, "run-1").to_dict()
    print("ROWS " + json.dumps({"rows": rows, "ok": report["ok"]}))
    spark.stop()
    """
)
WARM = """
from delta import configure_spark_with_delta_pip
from pyspark.sql import SparkSession

builder = (
    SparkSession.builder.master("local[1]")
    .config("spark.ui.enabled", "false")
    .config("spark.sql.extensions", "io.delta.sql.DeltaSparkSessionExtension")
    .config("spark.sql.catalog.spark_catalog", "org.apache.spark.sql.delta.catalog.DeltaCatalog")
)
configure_spark_with_delta_pip(builder).getOrCreate().stop()
"""
TASK = """import time
from pathlib import Path

from bricksmith.tasks import Task


class {cls}(Task):
    outputs = '{name}_t'
    reads = {reads!r}

    def run(self, ctx):
        root = Path(__file__).parents[3]
        with root.joinpath('runs.log').open('a') as log:
            log.write('{name}\\n')
        while {hold} and not root.joinpath('release').exists():
            time.sleep(0.1)
"""
TIMEOUT = 600


def _missing() -> str | None:
    pyspark = importlib.util.find_spec("pyspark")
    if pyspark is None or pyspark.origin is None or not (Path(pyspark.origin).parent / "jars").is_dir():
        return "classic pyspark is not installed (run with uv run --isolated --with pyspark==4.0.1)"
    if importlib.util.find_spec("delta") is None:
        return "delta-spark is not installed (run with --with delta-spark==4.0.0)"
    if shutil.which("java") is None:
        return "java is not on PATH"
    return None


@pytest.fixture(scope="module")
def delta_ready() -> None:
    reason = _missing()
    if reason and os.environ.get("BRICKSMITH_REQUIRE_LOCAL_SPARK") == "true":
        pytest.fail(reason)
    if reason:
        pytest.skip(reason)
    _warm_ivy_cache()


def _warm_ivy_cache() -> None:
    """Resolve the delta-spark jar once, alone, so concurrent workers never download it at Spark start."""
    last = ""
    for attempt in range(3):
        done = subprocess.run(
            [sys.executable, "-c", WARM],
            capture_output=True,
            text=True,
            timeout=TIMEOUT,
            env={**os.environ, "SPARK_LOCAL_IP": "127.0.0.1"},
            check=False,
        )
        if done.returncode == 0:
            return
        last = done.stderr[-2000:]
        time.sleep(2 * (attempt + 1))
    pytest.fail(f"could not resolve delta-spark once before the workers: {last}")


def project(root: Path, tasks: Mapping[str, tuple[tuple[str, ...], bool]]) -> Path:
    """Write tasks ``name -> (reads, hold)``; a held task waits for a ``release`` file before it finishes."""
    for name, (reads, hold) in tasks.items():
        path = root / "catalogs" / "main" / "flow" / f"{name}.py"
        path.parent.mkdir(parents=True, exist_ok=True)
        text = TASK.format(cls=name.title(), name=name, reads=[f"{r}_t" for r in reads], hold=hold)
        path.write_text(text, encoding="utf-8")
    (root / "worker.py").write_text(WORKER, encoding="utf-8")
    return root


def start(root: Path, *args: str) -> subprocess.Popen[str]:
    table = f"delta.`{root / 'queue'}`"
    return subprocess.Popen(
        [sys.executable, str(root / "worker.py"), args[0], str(root), table, *args[1:]],
        cwd=root,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
        env={**os.environ, "SPARK_LOCAL_IP": "127.0.0.1"},
    )


def finish(process: subprocess.Popen[str]) -> dict[str, object]:
    out, err = process.communicate(timeout=TIMEOUT)
    assert process.returncode == 0, err[-4000:]
    found: dict[str, object] = {}
    for line in out.splitlines():
        kind, _, data = line.partition(" ")
        if kind in ("SUMMARY", "ROWS"):
            found[kind] = json.loads(data)
    return found


def runs(root: Path) -> list[str]:
    log = root / "runs.log"
    return log.read_text(encoding="utf-8").split() if log.exists() else []


def tid(name: str) -> str:
    return f"main.flow.{name}"


@pytest.mark.usefixtures("delta_ready")
def test_two_worker_processes_run_each_task_exactly_once(tmp_path: Path) -> None:
    root = project(tmp_path, {
        "a": ((), False), "b": (("a",), False), "c": (("a",), False), "d": (("b", "c"), False), "e": (("a",), False),
    })  # fmt: skip
    finish(start(root, "freeze"))

    workers = [start(root, "work", name, "60") for name in ("w1", "w2")]
    results = [finish(w) for w in workers]

    executed = runs(root)
    assert sorted(executed) == ["a", "b", "c", "d", "e"]
    assert executed[0] == "a"
    assert executed.index("d") > max(executed.index("b"), executed.index("c"))
    ran = [t for r in results for t in r["SUMMARY"]["ran"]]  # type: ignore[index]
    assert sorted(ran) == sorted(tid(n) for n in "abcde")
    final = results[-1]["ROWS"]
    assert final["ok"] is True  # type: ignore[index]
    assert {(r["state"], r["claims"]) for r in final["rows"]} == {("succeeded", 1)}  # type: ignore[index]


@pytest.mark.usefixtures("delta_ready")
def test_a_killed_workers_task_is_reclaimed_and_a_restart_skips_finished_tasks(tmp_path: Path) -> None:
    root = project(tmp_path, {"a": ((), False), "slow": (("a",), True), "z": (("slow",), False)})
    finish(start(root, "freeze"))
    first = start(root, "work", "doomed", "20")
    deadline = time.monotonic() + TIMEOUT
    while "slow" not in runs(root):
        assert first.poll() is None, first.communicate()[1][-4000:]
        assert time.monotonic() < deadline, "the first worker never started the held task"
        time.sleep(0.5)

    os.killpg(first.pid, signal.SIGKILL)
    first.communicate(timeout=60)
    (root / "release").write_text("", encoding="utf-8")
    finish(start(root, "freeze"))  # a restart freezes the same plan again: a no-op
    second = finish(start(root, "work", "rescuer", "20"))

    assert runs(root) == ["a", "slow", "slow", "z"]
    assert second["SUMMARY"] == {"ran": [tid("slow"), tid("z")], "lost": []}
    rows = {r["task"]: r for r in second["ROWS"]["rows"]}  # type: ignore[index]
    assert (rows[tid("a")]["owner"], rows[tid("a")]["claims"]) == ("doomed", 1)
    assert (rows[tid("slow")]["owner"], rows[tid("slow")]["claims"], rows[tid("slow")]["state"]) == (
        "rescuer",
        2,
        "succeeded",
    )
    assert second["ROWS"]["ok"] is True  # type: ignore[index]
