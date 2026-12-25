"""The durable task queue in a Delta table on local Spark, shared by separate worker processes.

Each worker is its own Python process with its own local Spark session and Delta (``delta-spark``), all on one
path-based Delta table. Tasks append a marker line per execution to ``runs.log``, so the test counts executions.
Skipped where pyspark with its jars, delta-spark or Java is missing; ``scripts/local_spark_check.py`` runs it with the
skip turned into a failure: ``uv run --isolated --with pyspark==4.0.1 --with delta-spark==4.0.0 pytest
tests/unit/execution/test_task_queue_delta.py -q -rs``. The first session downloads the Delta jars once.

On a local disk Delta commits a version atomically inside one JVM only. Two JVMs that commit the same version can both
succeed, or leave the log with the loser's checksum, which no one can read again. Real storage refuses the second
commit, so the workers here write one at a time, under a file lock, and the conflict that two writers get is
proven by two threads of one process. A run that times out says where each worker was stopped and what the queue held.
"""

from __future__ import annotations

import contextlib
import importlib.util
import json
import os
import shutil
import signal
import subprocess
import sys
import textwrap
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

WORKER = textwrap.dedent(
    """
    import faulthandler
    import fcntl
    import json
    import signal
    import sys
    import threading
    import time
    from pathlib import Path

    faulthandler.register(signal.SIGUSR1, all_threads=True)

    from delta import configure_spark_with_delta_pip
    from pyspark.sql import SparkSession

    from bricksmith.context import ExecutionContext
    from bricksmith.graph import load_graph
    from bricksmith.plan import build_plan
    from bricksmith.runner import InMemoryTableIO
    from bricksmith.runner.queue import PENDING, QueueRow, freeze_plan, queue_report, run_worker
    from bricksmith.runner.queue_delta import DeltaQueueStore, SparkStatements

    mode, root, table = sys.argv[1], Path(sys.argv[2]), sys.argv[3]


    class OneWriterAtATime(SparkStatements):
        def run(self, statement, params=None):
            if statement.startswith("SELECT"):
                return super().run(statement, params)
            with root.joinpath("queue.lock").open("w") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                return super().run(statement, params)


    def contend(spark):
        # Two threads claim and give back a row of their own until an update conflicts; count claims and waits.
        waits, rounds, start = [], [], threading.Barrier(2)

        def wait(seconds):
            waits.append(seconds)
            time.sleep(seconds)

        def claim_often(task):
            own = DeltaQueueStore(SparkStatements(spark.newSession()), table, wait=wait)
            row = QueueRow("contend", task, 0, 0.0, (), "fp")
            for _ in range(30):
                start.wait(300)
                if waits:
                    break
                start.wait(300)  # both read the same waits before either writes again
                own.claim(row, now=1.0, owner=task, fence=task, lease_until=9.0)
                own.finish(row, fence=task, state=PENDING, result="", now=2.0)
                rounds.append(task)

        store = DeltaQueueStore(SparkStatements(spark), table)
        store.ensure()
        store.insert([QueueRow("contend", task, 0, 0.0, (), "fp") for task in ("x", "y")])
        threads = [threading.Thread(target=claim_often, args=(task,), daemon=True) for task in ("x", "y")]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        claims = {row.task_id: row.claims for row in store.rows("contend")}
        print("CONTEND " + json.dumps({"waits": len(waits), "rounds": len(rounds), "claims": claims}))


    builder = (
        SparkSession.builder.master("local[1]")
        .appName("bricksmith-queue-" + mode)
        .config("spark.ui.enabled", "false")
        .config("spark.ui.showConsoleProgress", "false")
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
    if mode == "contend":
        contend(spark)
        spark.stop()
        sys.exit()
    context = ExecutionContext(environment="test", parameters={})
    plan = build_plan(load_graph(root, context=context))
    store = DeltaQueueStore(OneWriterAtATime(spark), table)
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


@dataclass(frozen=True)
class Worker:
    """One worker process; it writes to files, so it never waits for someone to read what it wrote."""

    name: str
    root: Path
    process: subprocess.Popen[bytes]

    def wrote(self, stream: str) -> str:
        """Return all it wrote so far to ``out`` or ``err``."""
        return (self.root / f"{self.name}.{stream}").read_text(encoding="utf-8", errors="replace")

    def kill(self) -> None:
        """End the worker and its JVM."""
        with contextlib.suppress(ProcessLookupError):
            os.killpg(self.process.pid, signal.SIGKILL)
        self.process.wait(timeout=60)


def start(root: Path, mode: str, *args: str) -> Worker:
    """Start ``worker.py`` in ``mode``; it is named by its worker id, else by the mode."""
    name = args[0] if args else mode
    with (root / f"{name}.out").open("wb") as out, (root / f"{name}.err").open("wb") as err:
        process = subprocess.Popen(
            [sys.executable, str(root / "worker.py"), mode, str(root), f"delta.`{root / 'queue'}`", *args],
            cwd=root,
            stdout=out,
            stderr=err,
            start_new_session=True,
            env={**os.environ, "SPARK_LOCAL_IP": "127.0.0.1"},
        )
    return Worker(name, root, process)


def finish(*workers: Worker, timeout: float = TIMEOUT) -> list[dict[str, Any]]:
    """Wait for all the workers at once and return what each reported; none outlives the call."""
    deadline = time.monotonic() + timeout
    try:
        while None in (codes := [w.process.poll() for w in workers]) and not any(codes):
            if time.monotonic() > deadline:
                pytest.fail(_stopped(workers, timeout), pytrace=False)
            time.sleep(0.2)
        failed = [f"{w.name} ended with {w.process.returncode}: {w.wrote('err')[-4000:]}" for w in workers
                  if w.process.returncode]  # fmt: skip
        assert not failed, "\n".join(failed)
    finally:
        for worker in workers:
            worker.kill()
    return [_reported(w) for w in workers]


def _reported(worker: Worker) -> dict[str, Any]:
    found: dict[str, Any] = {}
    for line in worker.wrote("out").splitlines():
        kind, _, data = line.partition(" ")
        if kind in ("SUMMARY", "ROWS", "CONTEND"):
            found[kind] = json.loads(data)
    return found


def _stopped(workers: Sequence[Worker], timeout: float) -> str:
    """Say which workers did not end, where each was stopped, what each wrote and the rows of the queue now."""
    parts = [f"after {timeout:g} s:"]
    for worker in workers:
        out, err = worker.wrote("out"), worker.wrote("err")
        code = worker.process.poll()
        parts.append(f"== {worker.name} " + ("is still running" if code is None else f"ended with {code}"))
        parts.append(f"-- its last output\n{out[-1000:]}\n-- its last errors ({len(err)} characters)\n{err[-2000:]}")
        if code is None:
            parts.append(_stacks(worker, len(out), len(err)))
    for worker in workers:
        worker.kill()  # a stopped worker may hold the queue's lock
    reader = start(workers[0].root, "rows")
    try:
        reader.process.wait(timeout=40)  # the CI job ends at 15 minutes, and the wait before this took 10
        parts.append(f"== the queue\n{reader.wrote('out')[-4000:] or reader.wrote('err')[-4000:]}")
    except subprocess.TimeoutExpired:
        parts.append(f"== the queue could not be read in 40 s\n{reader.wrote('err')[-2000:]}")
    finally:
        reader.kill()
    return "\n".join(parts)


def _stacks(worker: Worker, out: int, err: int) -> str:
    """Make a running worker write its Python stacks, and its JVM the stack of the call Python waits for."""
    os.kill(worker.process.pid, signal.SIGUSR1)
    if shutil.which("pgrep"):
        found = subprocess.run(
            ["pgrep", "-g", str(worker.process.pid), "java"], capture_output=True, text=True, check=False
        )
        for pid in found.stdout.split():
            with contextlib.suppress(ProcessLookupError):
                os.kill(int(pid), signal.SIGQUIT)
    time.sleep(3)
    calls = [t.splitlines()[:40] for t in worker.wrote("out")[out:].split("\n\n") if "py4j.commands" in t]
    java = "\n".join(line for call in calls[:4] for line in call)
    return f"-- its Python stacks\n{worker.wrote('err')[err:][:6000]}\n-- its calls in the JVM\n{java or 'none'}"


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

    results = finish(*(start(root, "work", name, "60") for name in ("w1", "w2")))

    executed = runs(root)
    assert sorted(executed) == ["a", "b", "c", "d", "e"]
    assert executed[0] == "a"
    assert executed.index("d") > max(executed.index("b"), executed.index("c"))
    ran = [t for r in results for t in r["SUMMARY"]["ran"]]
    assert sorted(ran) == sorted(tid(n) for n in "abcde")
    final = results[-1]["ROWS"]
    assert final["ok"] is True
    assert {(r["state"], r["claims"]) for r in final["rows"]} == {("succeeded", 1)}

    [contended] = finish(start(root, "contend"))
    assert contended["CONTEND"]["waits"] > 0, "no update of the two threads conflicted"
    assert sum(contended["CONTEND"]["claims"].values()) == contended["CONTEND"]["rounds"]


@pytest.mark.usefixtures("delta_ready")
def test_a_killed_workers_task_is_reclaimed_and_a_restart_skips_finished_tasks(tmp_path: Path) -> None:
    root = project(tmp_path, {"a": ((), False), "slow": (("a",), True), "z": (("slow",), False)})
    finish(start(root, "freeze"))
    first = start(root, "work", "doomed", "20")
    deadline = time.monotonic() + TIMEOUT
    while "slow" not in runs(root):
        assert first.process.poll() is None, first.wrote("err")[-4000:]
        if time.monotonic() > deadline:
            pytest.fail("the first worker never started the held task; " + _stopped([first], TIMEOUT), pytrace=False)
        time.sleep(0.5)

    first.kill()
    (root / "release").write_text("", encoding="utf-8")
    finish(start(root, "freeze"))  # a restart freezes the same plan again: a no-op
    [second] = finish(start(root, "work", "rescuer", "20"))

    assert runs(root) == ["a", "slow", "slow", "z"]
    assert second["SUMMARY"] == {"ran": [tid("slow"), tid("z")], "lost": []}
    rows = {r["task"]: r for r in second["ROWS"]["rows"]}
    assert (rows[tid("a")]["owner"], rows[tid("a")]["claims"]) == ("doomed", 1)
    assert (rows[tid("slow")]["owner"], rows[tid("slow")]["claims"], rows[tid("slow")]["state"]) == (
        "rescuer",
        2,
        "succeeded",
    )
    assert second["ROWS"]["ok"] is True


FAKE_WORKER = """
import faulthandler, signal, sys, time
from pathlib import Path

faulthandler.register(signal.SIGUSR1, all_threads=True)


def wait_for_the_other():
    Path("waiting").touch()
    time.sleep(600)


if sys.argv[1] == "rows":
    print('ROWS {"rows": [{"task": "main.flow.a", "owner": "w1"}]}')
elif sys.argv[4] == "w1":
    print("w1 claimed a", flush=True)
    wait_for_the_other()
else:
    sys.stderr.write("x" * 300_000)  # more than a pipe holds
"""


def test_a_run_that_times_out_says_which_worker_stopped_where_and_the_rows_of_the_queue(tmp_path: Path) -> None:
    (tmp_path / "worker.py").write_text(FAKE_WORKER, encoding="utf-8")
    first, second = (start(tmp_path, "work", name, "60") for name in ("w1", "w2"))
    assert second.process.wait(timeout=60) == 0
    deadline = time.monotonic() + 60
    while not (tmp_path / "waiting").exists() and time.monotonic() < deadline:
        time.sleep(0.05)

    with pytest.raises(pytest.fail.Exception) as raised:
        finish(first, second, timeout=0.5)

    said = str(raised.value)
    assert "after 0.5 s:" in said
    assert "== w1 is still running\n-- its last output\nw1 claimed a" in said
    assert "in wait_for_the_other" in said
    assert "== w2 ended with 0" in said
    assert "(300000 characters)" in said
    assert '"owner": "w1"' in said.partition("== the queue")[2]
    assert len(said) < 20_000
    assert first.process.returncode == -signal.SIGKILL


def test_a_worker_that_fails_ends_the_others_and_its_errors_are_shown(tmp_path: Path) -> None:
    text = FAKE_WORKER.replace("else:", "else:\n    sys.exit('the table cannot be read')")
    (tmp_path / "worker.py").write_text(text, encoding="utf-8")
    first, second = (start(tmp_path, "work", name, "60") for name in ("w1", "w2"))

    with pytest.raises(AssertionError, match="w2 ended with 1: the table cannot be read"):
        finish(first, second, timeout=60)

    assert first.process.returncode == -signal.SIGKILL
