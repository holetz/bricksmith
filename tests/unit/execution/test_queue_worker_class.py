"""Queue claims routed by worker class: an exclusive task goes only to a worker of its class."""

from __future__ import annotations

import textwrap
import threading
from typing import TYPE_CHECKING

from bricksmith.context import ExecutionContext
from bricksmith.graph import load_graph
from bricksmith.plan import build_plan
from bricksmith.runner import InMemoryTableIO
from bricksmith.runner.launcher import ThreadWorkerPool
from bricksmith.runner.queue import PENDING, SUCCEEDED, MemoryQueueStore, freeze_plan, run_worker

if TYPE_CHECKING:
    from pathlib import Path

    from bricksmith.plan import Plan

CTX = ExecutionContext(environment="test", parameters={})
FLOW = """
from bricksmith.tasks import Task


class Light(Task):
    outputs = "light_t"

    def run(self, ctx):
        ctx.write("light_t", 1)


class Heavy(Task):
    outputs = "heavy_t"
    ops = {"worker_class": "wide"}

    def run(self, ctx):
        ctx.write("heavy_t", 1)
"""
LIGHT, HEAVY = "main.flow.light", "main.flow.heavy"


def plan_of(root: Path) -> Plan:
    path = root / "catalogs" / "main" / "flow" / "flow.py"
    path.parent.mkdir(parents=True)
    path.write_text(textwrap.dedent(FLOW), encoding="utf-8")
    return build_plan(load_graph(root, context=CTX))


def work(plan: Plan, store: MemoryQueueStore, root: Path, **options: object) -> list[str]:
    summary = run_worker(
        plan, store, run_id="r1", project_root=root, execution=CTX, table_io=InMemoryTableIO(),
        revision="rev", poll_seconds=0, **options,  # type: ignore[arg-type]
    )  # fmt: skip
    return list(summary.ran)


def states(store: MemoryQueueStore) -> dict[str, str]:
    return {r.task_id: r.state for r in store.rows("r1")}


def test_a_default_worker_leaves_the_exclusive_task_and_its_class_worker_takes_it(tmp_path: Path) -> None:
    plan = plan_of(tmp_path)
    assert {e.task_id: dict(e.ops) for e in plan.entries}[HEAVY] == {"worker_class": "wide"}
    store = MemoryQueueStore()
    freeze_plan(plan, store, "r1")

    assert work(plan, store, tmp_path, worker_class="default") == [LIGHT]
    assert states(store) == {LIGHT: SUCCEEDED, HEAVY: PENDING}

    assert work(plan, store, tmp_path, worker_class="wide") == [HEAVY]
    assert states(store) == {LIGHT: SUCCEEDED, HEAVY: SUCCEEDED}


def test_a_class_worker_takes_nothing_of_another_class(tmp_path: Path) -> None:
    plan = plan_of(tmp_path)
    store = MemoryQueueStore()
    freeze_plan(plan, store, "r1")

    assert work(plan, store, tmp_path, worker_class="wide") == [HEAVY]
    assert states(store)[LIGHT] == PENDING


def test_a_worker_without_a_class_claims_any_row(tmp_path: Path) -> None:
    plan = plan_of(tmp_path)
    store = MemoryQueueStore()
    freeze_plan(plan, store, "r1")

    assert sorted(work(plan, store, tmp_path)) == sorted([LIGHT, HEAVY])


def test_the_thread_pool_hands_the_class_to_the_body() -> None:
    seen: list[tuple[str, str]] = []
    done = threading.Event()

    def body(worker_id: str, stopped: threading.Event, worker_class: str) -> None:  # noqa: ARG001 - the pool's call
        seen.append((worker_id, worker_class))
        done.set()

    pool = ThreadWorkerPool(body, with_class=True)
    worker_id = pool.start("wide")
    pool.join(5)
    assert done.is_set()
    assert seen == [(worker_id, "wide")]
    assert not pool.errors
