"""The runner hands every table write its task, run, plan, revision, period and slice; the history lists the writes."""

# ruff: noqa: PT018 - dense assertions in synthetic tests

from __future__ import annotations

import json
import textwrap
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING, Any

from bricksmith.context import ExecutionContext
from bricksmith.graph import load_graph
from bricksmith.plan import build_plan
from bricksmith.runner import InMemoryTableIO, apply_plan
from bricksmith.slicing import ExecutionSlice
from bricksmith.storage.provenance import PROPERTY_PREFIX, WriteProvenance, read_history

if TYPE_CHECKING:
    from pathlib import Path

CTX = ExecutionContext(environment="test", parameters={})


class Spy(InMemoryTableIO):
    def __init__(self) -> None:
        super().__init__()
        self.seen: list[dict[str, Any]] = []

    def write(self, physical: str, data: object, *, operation: str, options: Any = None) -> None:  # noqa: ANN401
        self.seen.append(dict(options or {}))
        super().write(physical, data, operation=operation)


def _project(root: Path) -> None:
    path = root / "catalogs/main/sales/raw.py"
    path.parent.mkdir(parents=True)
    path.write_text(
        textwrap.dedent(
            """
            from bricksmith.tasks import Task

            class Raw(Task):
                outputs = "raw_orders"

                def run(self, ctx):
                    ctx.write("raw_orders", [1])
            """
        ),
        encoding="utf-8",
    )
    (root / "bricksmith.toml").write_text("", encoding="utf-8")


def test_every_write_carries_task_run_plan_and_revision(tmp_path: Path) -> None:
    _project(tmp_path)
    graph = load_graph(tmp_path)
    plan = build_plan(graph)
    spy = Spy()
    apply_plan(plan, graph, project_root=tmp_path, execution=CTX, table_io=spy, run_id="run-7", revision="abc123")
    assert spy.seen[0]["provenance"] == {
        "task": "main.sales.raw",
        "run": "run-7",
        "plan": plan.fingerprint,
        "revision": "abc123",
    }


def test_the_revision_defaults_to_the_projects_git_state(tmp_path: Path) -> None:
    _project(tmp_path)
    graph = load_graph(tmp_path)
    spy = Spy()
    apply_plan(build_plan(graph), graph, project_root=tmp_path, execution=CTX, table_io=spy)
    stamp = spy.seen[0]["provenance"]
    assert stamp["revision"] and stamp["run"]


PERIOD_PROJECT = """
from bricksmith.tasks import SliceTable


class Frame:
    dtypes = [("id", "bigint"), ("closing", "date")]


class MonthlySales(SliceTable):
    schema = {"id": "bigint", "closing": "date"}
    partition_by = "closing"
    period = "month_end"

    def build(self, ctx):
        return Frame()
"""


def _period_project(root: Path) -> None:
    path = root / "catalogs/main/sales/tables.py"
    path.parent.mkdir(parents=True)
    path.write_text(PERIOD_PROJECT, encoding="utf-8")
    (root / "bricksmith.toml").write_text("", encoding="utf-8")


def test_a_period_write_records_the_period_and_a_sliced_one_its_slice(tmp_path: Path) -> None:
    _period_project(tmp_path)
    graph = load_graph(tmp_path)
    plan = build_plan(graph, period=date(2026, 3, 31), period_exact=True)
    full, narrowed = Spy(), Spy()
    apply_plan(plan, graph, project_root=tmp_path, execution=CTX, table_io=full, revision="abc")
    sliced = ExecutionContext(environment="test", slice=ExecutionSlice("zone", ("north",), "north", {}))
    apply_plan(plan, graph, project_root=tmp_path, execution=sliced, table_io=narrowed, revision="abc")
    assert full.seen[0]["provenance"]["period"] == "2026-03-31" and "slice" not in full.seen[0]["provenance"]
    assert narrowed.seen[0]["provenance"]["slice"] == "zone=north"


class Row(dict[str, object]):
    pass


class HistorySpark:
    def __init__(self, rows: list[dict[str, object]], *, fails: bool = False) -> None:
        self.rows, self.fails, self.statements = rows, fails, []

    def sql(self, statement: str) -> HistorySpark:
        self.statements.append(statement)
        if self.fails:
            msg = "TABLE_OR_VIEW_NOT_FOUND"
            raise RuntimeError(msg)
        return self

    def collect(self) -> list[Row]:
        return [Row(r) for r in self.rows]


def _stamp(**facts: str) -> WriteProvenance:
    return WriteProvenance("main.sales.monthly_sales", "r1", "fp", "abc", **facts)


def test_the_history_lists_writes_newest_first_with_their_coverage() -> None:
    at = datetime(2026, 4, 1, 8, tzinfo=UTC)
    stamp = _stamp(period="2026-03-31")
    props = json.dumps({PROPERTY_PREFIX + k: v for k, v in stamp.to_dict().items()})
    rows = [
        {"timestamp": at, "operation": "WRITE", "userMetadata": None},
        {"timestamp": at + timedelta(minutes=2), "operation": "SET TBLPROPERTIES",
         "operationParameters": {"properties": props}},
        {"timestamp": at - timedelta(days=1), "operation": "MERGE",
         "userMetadata": _stamp(period="2026-02-28").to_metadata()},
        {"timestamp": (at + timedelta(minutes=5)).replace(tzinfo=None).isoformat(), "operation": "OPTIMIZE"},
    ]  # fmt: skip
    spark = HistorySpark(rows)
    events = read_history(spark, "main.sales.monthly_sales", limit=50)
    assert [e.operation for e in events] == ["OPTIMIZE", "SET TBLPROPERTIES", "WRITE", "MERGE"]
    assert [e.data for e in events] == [False, False, True, True]
    assert events[0].time == at + timedelta(minutes=5)
    assert events[2].provenance == stamp
    assert events[3].provenance is not None and events[3].provenance.period == "2026-02-28"
    assert spark.statements == ["DESCRIBE HISTORY `main`.`sales`.`monthly_sales` LIMIT 50"]


def test_a_table_without_history_has_no_writes() -> None:
    assert read_history(HistorySpark([], fails=True), "main.sales.view") == ()


def test_the_coverage_is_stored_only_when_set() -> None:
    assert set(_stamp().properties()) == {PROPERTY_PREFIX + n for n in ("task", "run", "plan", "revision")}
    assert WriteProvenance.from_metadata(_stamp(slice="zone=a").to_metadata()) == _stamp(slice="zone=a")
