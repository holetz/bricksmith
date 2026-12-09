"""Opening a queue runs the preflight first: a finding writes no row and starts no worker; a resume skips it."""

from __future__ import annotations

import textwrap
from typing import TYPE_CHECKING

import pytest

from bricksmith.context import ExecutionContext
from bricksmith.errors import PlanError
from bricksmith.graph import load_graph
from bricksmith.plan import build_plan
from bricksmith.runner import InMemoryTableIO
from bricksmith.runner.queue import PENDING, MemoryQueueStore, freeze_plan, run_worker
from bricksmith.runner.queue_preflight import SCHEMA, QueuePreflight, QueuePreflightError

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

    from bricksmith.plan import Plan

CTX = ExecutionContext(environment="test", parameters={})
PROJECT = """
    from bricksmith.tasks import OverwriteTable


    class Ledger(OverwriteTable):
        schema = {"id": "bigint", "amount": "double"}

        def build(self, ctx):
            raise AssertionError("no worker may run a task of a refused queue")
"""
LEDGER = "main.books.ledger"


@pytest.fixture
def queue_preflight_open_root(tmp_path: Path) -> Path:
    path = tmp_path / "catalogs/main/books/tables.py"
    path.parent.mkdir(parents=True)
    path.write_text(textwrap.dedent(PROJECT), encoding="utf-8")
    return tmp_path


@pytest.fixture
def queue_preflight_open_plan(queue_preflight_open_root: Path) -> Plan:
    return build_plan(load_graph(queue_preflight_open_root, context=CTX))


class Columns:
    def __init__(self, tables: Mapping[str, Mapping[str, str]]) -> None:
        self.tables = dict(tables)
        self.reads = 0

    def columns(self, physical: str) -> Mapping[str, str] | None:
        self.reads += 1
        return self.tables.get(physical)


def test_a_divergent_schema_refuses_the_open_and_writes_no_row(
    queue_preflight_open_root: Path, queue_preflight_open_plan: Plan
) -> None:
    store = MemoryQueueStore()
    reader = Columns({LEDGER: {"id": "bigint", "amount": "string"}})
    with pytest.raises(QueuePreflightError) as caught:
        freeze_plan(queue_preflight_open_plan, store, "r1", preflight=QueuePreflight(reader=reader))
    (finding,) = caught.value.report.findings
    assert (finding.task_id, finding.kind, finding.subject) == (LEDGER, SCHEMA, LEDGER)
    assert "amount (declared double, table string)" in finding.cause
    assert store.rows("r1") == []
    with pytest.raises(PlanError, match="not queued"):
        run_worker(
            queue_preflight_open_plan,
            store,
            run_id="r1",
            project_root=queue_preflight_open_root,
            execution=CTX,
            table_io=InMemoryTableIO(),
        )


def test_a_clean_plan_opens_and_a_resume_does_not_rerun_the_preflight(queue_preflight_open_plan: Plan) -> None:
    store = MemoryQueueStore()
    reader = Columns({LEDGER: {"id": "bigint", "amount": "double"}})
    rows = freeze_plan(queue_preflight_open_plan, store, "r1", preflight=QueuePreflight(reader=reader))
    assert [(r.task_id, r.state) for r in rows] == [(LEDGER, PENDING)]
    assert reader.reads == 1
    reader.tables[LEDGER] = {"id": "int"}  # the table changed after the queue opened
    assert freeze_plan(queue_preflight_open_plan, store, "r1", preflight=QueuePreflight(reader=reader)) == rows
    assert reader.reads == 1


def test_a_missing_table_opens(queue_preflight_open_plan: Plan) -> None:
    store = MemoryQueueStore()
    assert len(freeze_plan(queue_preflight_open_plan, store, "r1", preflight=QueuePreflight(reader=Columns({})))) == 1


def test_without_a_preflight_the_queue_opens_as_before(queue_preflight_open_plan: Plan) -> None:
    assert len(freeze_plan(queue_preflight_open_plan, MemoryQueueStore(), "r1")) == 1
