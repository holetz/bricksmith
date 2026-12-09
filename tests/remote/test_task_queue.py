"""The durable task queue on a Unity Catalog table, shared by worker processes through a warehouse and Spark Connect.

The queue table lives in the test-owned schema (dropped and verified by ``test_schema``); the workers are local Python
processes that reach it, one through a serverless SQL warehouse (:class:`~bricksmith.monitor.stability.sql.SqlRunner`)
and one through the context's Databricks Connect session (:class:`~bricksmith.runner.queue_delta.SparkStatements`).
Tasks only append a marker line to a local log, so executions are counted and nothing else is written to the
workspace. When the workspace refuses a Spark Connect session, both workers use the warehouse and the test warns that
the Spark path stayed unproven.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import textwrap
import time
import warnings
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.context import ExecutionContext
from bricksmith.graph import load_graph
from bricksmith.monitor.stability.sql import SqlRunner
from bricksmith.plan import build_plan
from bricksmith.runner.queue import CLAIMED, FAILED, SUCCEEDED, freeze_plan, queue_report
from bricksmith.runner.queue_delta import DeltaQueueStore
from tests.fixtures.remote import ROOT

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping
    from pathlib import Path

    from bricksmith.clients import Clients
    from bricksmith.plan import Plan

RUN = "run-1"
TIMEOUT = 900
WORKER = textwrap.dedent(
    """
    import json
    import sys
    from pathlib import Path

    from bricksmith.clients import Clients
    from bricksmith.context import ExecutionContext, resolve_context
    from bricksmith.graph import load_graph
    from bricksmith.plan import build_plan
    from bricksmith.runner import InMemoryTableIO
    from bricksmith.runner.queue import run_worker
    from bricksmith.runner.queue_delta import DeltaQueueStore, SparkStatements
    from tests.fixtures.remote import dotenv

    runner, root, table, worker, lease, warehouse = sys.argv[1:7]
    clients = Clients(resolve_context(dotenv=dotenv()))
    if runner == "warehouse":
        from bricksmith.monitor.stability.sql import SqlRunner

        sql = SqlRunner(clients.workspace(), warehouse, poll_seconds=0.5)
    else:
        sql = SparkStatements(clients.spark())
    context = ExecutionContext(environment="test", parameters={})
    plan = build_plan(load_graph(Path(root), context=context))
    tables = InMemoryTableIO({t.physical: 1 for e in plan.entries for t in e.targets})
    summary = run_worker(
        plan, DeltaQueueStore(sql, table), run_id="run-1", project_root=Path(root), execution=context,
        table_io=tables, worker_id=worker, lease_seconds=float(lease), poll_seconds=1.0, revision="test",
    )
    print("SUMMARY " + json.dumps({"ran": list(summary.ran), "lost": list(summary.lost)}), flush=True)
    """
)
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
            time.sleep(0.2)
"""


class Queue:
    """One queue table in the test schema, a synthetic project, and the worker processes started on it."""

    def __init__(self, root: Path, table: str, warehouse: str, second: str, clients: Clients) -> None:
        self.root, self.table, self.warehouse, self.second = root, table, warehouse, second
        self.store = DeltaQueueStore(SqlRunner(clients.workspace(), warehouse, poll_seconds=0.5), table)
        self.workers: list[subprocess.Popen[str]] = []

    def project(self, tasks: Mapping[str, tuple[tuple[str, ...], bool]]) -> Plan:
        """Write tasks ``name -> (reads, hold)``, freeze their plan into the queue and return it."""
        for name, (reads, hold) in tasks.items():
            path = self.root / "catalogs" / "main" / "flow" / f"{name}.py"
            path.parent.mkdir(parents=True, exist_ok=True)
            text = TASK.format(cls=name.title(), name=name, reads=[f"{r}_t" for r in reads], hold=hold)
            path.write_text(text, encoding="utf-8")
        (self.root / "worker.py").write_text(WORKER, encoding="utf-8")
        plan = build_plan(load_graph(self.root, context=ExecutionContext(environment="test", parameters={})))
        freeze_plan(plan, self.store, RUN)
        return plan

    def start(self, runner: str, worker: str, lease: float) -> subprocess.Popen[str]:
        """Start one worker process through ``runner`` (``warehouse`` or ``spark``)."""
        args = [runner, str(self.root), self.table, worker, str(lease), self.warehouse]
        environment = {
            **os.environ,
            "PYTHONPATH": os.pathsep.join(filter(None, [str(ROOT), os.environ.get("PYTHONPATH")])),
        }
        process = subprocess.Popen(
            [sys.executable, str(self.root / "worker.py"), *args],
            cwd=self.root,
            env=environment,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )
        self.workers.append(process)
        return process

    def runs(self) -> list[str]:
        """The tasks executed so far, in order, one entry per execution."""
        log = self.root / "runs.log"
        return log.read_text(encoding="utf-8").split() if log.exists() else []

    def rows(self) -> dict[str, Any]:
        """The run's rows by task name."""
        return {r.task_id.rsplit(".", 1)[-1]: r for r in self.store.rows(RUN)}

    def stop(self) -> None:
        """Kill every worker still running."""
        for process in self.workers:
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGKILL)
                process.communicate(timeout=60)


def finish(process: subprocess.Popen[str]) -> dict[str, list[str]]:
    """Wait for a worker; return its summary."""
    out, err = process.communicate(timeout=TIMEOUT)
    assert process.returncode == 0, err[-4000:]
    line = next(line for line in out.splitlines() if line.startswith("SUMMARY "))
    return json.loads(line.removeprefix("SUMMARY "))


def _warehouse(clients: Clients) -> str:
    """Return the id of a serverless SQL warehouse of the selected workspace."""
    found = [w for w in clients.workspace().warehouses.list() if getattr(w, "enable_serverless_compute", False)]
    assert found, "the selected workspace has no serverless SQL warehouse"
    return str(found[0].id)


def _second_runner(clients: Clients) -> str:
    """``spark`` when the workspace opens a Spark Connect session, else ``warehouse`` with a warning."""
    try:
        clients.spark().sql("SELECT 1").collect()
    except Exception as error:  # noqa: BLE001 - any refusal leaves the Spark path unproven, never failed
        warnings.warn(f"UNPROVEN: Spark Connect refused ({error}); both workers use the warehouse", stacklevel=1)
        return "warehouse"
    return "spark"


@pytest.fixture
def task_queue_queue(
    remote_context: ExecutionContext, remote_clients: Clients, test_schema: str, tmp_path: Path
) -> Iterator[Queue]:
    table = f"{remote_context.catalog}.{test_schema}.task_queue"
    found = Queue(tmp_path, table, _warehouse(remote_clients), _second_runner(remote_clients), remote_clients)
    try:
        yield found
    finally:
        found.stop()


def test_two_workers_through_a_warehouse_and_spark_run_each_task_exactly_once(task_queue_queue: Queue) -> None:
    plan = task_queue_queue.project(
        {"a": ((), False), "b": (("a",), False), "c": (("a",), False), "d": (("b", "c"), False)}
    )

    workers = [
        task_queue_queue.start("warehouse", "w-warehouse", 60),
        task_queue_queue.start(task_queue_queue.second, "w-second", 60),
    ]
    summaries = [finish(w) for w in workers]

    executed = task_queue_queue.runs()
    assert sorted(executed) == ["a", "b", "c", "d"]
    assert executed[0] == "a"
    assert executed.index("d") > max(executed.index("b"), executed.index("c"))
    assert sorted(t for s in summaries for t in s["ran"]) == [f"main.flow.{n}" for n in "abcd"]
    assert {(r.state, r.claims, r.suspect) for r in task_queue_queue.rows().values()} == {(SUCCEEDED, 1, False)}
    assert queue_report(plan, task_queue_queue.store, RUN).ok


def test_a_killed_workers_task_is_taken_over_and_its_stale_token_is_refused(task_queue_queue: Queue) -> None:
    plan = task_queue_queue.project({"a": ((), False), "slow": (("a",), True), "z": (("slow",), False)})
    doomed = task_queue_queue.start(task_queue_queue.second, "doomed", 30)
    deadline = time.monotonic() + TIMEOUT
    while "slow" not in task_queue_queue.runs():
        assert doomed.poll() is None, doomed.communicate()[1][-4000:]
        assert time.monotonic() < deadline, "the first worker never started the held task"
        time.sleep(1)
    held = task_queue_queue.rows()["slow"]
    assert (held.state, held.owner) == (CLAIMED, "doomed")

    os.killpg(doomed.pid, signal.SIGKILL)
    doomed.communicate(timeout=60)
    (task_queue_queue.root / "release").write_text("", encoding="utf-8")
    rescuer = finish(task_queue_queue.start("warehouse", "rescuer", 30))

    assert task_queue_queue.runs() == ["a", "slow", "slow", "z"]
    assert rescuer == {"ran": ["main.flow.slow", "main.flow.z"], "lost": []}
    taken = task_queue_queue.rows()["slow"]
    assert (taken.state, taken.owner, taken.claims, taken.reclaims, taken.suspect) == (
        SUCCEEDED,
        "rescuer",
        2,
        1,
        False,
    )

    now = time.time()
    task_queue_queue.store.renew(held, fence=held.token, lease_until=now + 60, now=now)
    task_queue_queue.store.finish(held, fence=held.token, state=FAILED, result="", now=now)
    after = task_queue_queue.rows()["slow"]
    assert (after.state, after.owner, after.token, after.updated) == (SUCCEEDED, "rescuer", taken.token, taken.updated)
    assert queue_report(plan, task_queue_queue.store, RUN).ok
