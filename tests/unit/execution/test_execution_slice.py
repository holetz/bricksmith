"""Execution slices at run time: declared tables are read filtered, written narrowed and tagged with the scope."""

from __future__ import annotations

import textwrap
from typing import TYPE_CHECKING

import pytest

from bricksmith.context import ExecutionContext
from bricksmith.errors import ValidationError
from bricksmith.graph import load_graph
from bricksmith.plan import PlanEntry, ReadBinding, Target, build_plan
from bricksmith.runner import InMemoryTableIO, apply_plan
from bricksmith.runner.context import TaskContext
from bricksmith.slicing import ExecutionSlice

if TYPE_CHECKING:
    from pathlib import Path

PROJECT = """
    from bricksmith.tasks import OverwriteTable


    class Rows(list):
        dtypes = [("zone", "string"), ("visits", "bigint")]


    class RawVisits(OverwriteTable):
        schema = {"zone": "string", "visits": "bigint"}

        def build(self, ctx):
            return Rows()


    class ZoneVisits(OverwriteTable):
        schema = {"zone": "string", "visits": "bigint"}
        reads = ("raw_visits",)

        def build(self, ctx):
            return Rows({"zone": row["zone"], "visits": row["visits"] * 10} for row in ctx.read("raw_visits"))
"""
RAW = "main.web.raw_visits"
ZONES = "main.web.zone_visits"
RAW_ROWS = [{"zone": "east", "visits": 1}, {"zone": "west", "visits": 2}, {"zone": "north", "visits": 3}]
OLD_ROWS = [{"zone": "east", "visits": 0}, {"zone": "west", "visits": 0}, {"zone": "north", "visits": 0}]
TABLES = {"raw_visits": "zone", "zone_visits": "zone"}


def sliced(*values: str) -> ExecutionContext:
    chosen = ExecutionSlice("zone", values, ",".join(values) or "all", TABLES)
    return ExecutionContext(environment="test", slice=chosen)


def run(tmp_path: Path, execution: ExecutionContext) -> InMemoryTableIO:
    path = tmp_path / "catalogs/main/web/tables.py"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(PROJECT), encoding="utf-8")
    graph = load_graph(tmp_path)
    plan = build_plan(graph, roots=[ZONES], upstream=False, partial=True)
    assert not plan.errors
    io = InMemoryTableIO({RAW: list(RAW_ROWS), ZONES: list(OLD_ROWS)})
    report = apply_plan(plan, graph, project_root=tmp_path, execution=execution, table_io=io)
    assert report.ok, report.to_dict()
    return io


def by_zone(table: object) -> list[dict[str, object]]:
    assert isinstance(table, list)
    rows: list[dict[str, object]] = list(table)  # pyright: ignore[reportUnknownArgumentType]
    return sorted(rows, key=lambda row: str(row["zone"]))


def test_a_sliced_run_reads_and_writes_only_the_slice(tmp_path: Path) -> None:
    io = run(tmp_path, sliced("east", "north"))
    assert by_zone(io.tables[ZONES]) == [
        {"zone": "east", "visits": 10},
        {"zone": "north", "visits": 30},
        {"zone": "west", "visits": 0},
    ]
    assert io.properties[ZONES] == {
        "bricksmith.slice.column": "zone",
        "bricksmith.slice.dimension": "zone",
        "bricksmith.slice.selection": "east,north",
        "bricksmith.slice.values": "east,north",
    }


def test_all_runs_everything_and_records_it(tmp_path: Path) -> None:
    io = run(tmp_path, sliced())
    assert by_zone(io.tables[ZONES]) == [
        {"zone": "east", "visits": 10},
        {"zone": "north", "visits": 30},
        {"zone": "west", "visits": 20},
    ]
    assert io.properties[ZONES]["bricksmith.slice.values"] == "all"


def test_a_run_without_a_slice_reads_whole_and_records_nothing(tmp_path: Path) -> None:
    io = run(tmp_path, ExecutionContext(environment="test"))
    assert len(io.tables[ZONES]) == 3  # pyright: ignore[reportArgumentType]
    assert io.properties == {}


def _entry(target: str = ZONES) -> PlanEntry:
    binding = ReadBinding("raw_visits", "data", RAW)
    out = Target(target.rsplit(".", 1)[-1], target, ("overwrite",))
    return PlanEntry("t", "run", "", "root", "table", "p.py", "T", reads=(binding,), targets=(out,))


def test_the_task_sees_the_slice_and_undeclared_tables_are_read_whole() -> None:
    io = InMemoryTableIO({RAW: list(RAW_ROWS)})
    execution = ExecutionContext(environment="test", slice=ExecutionSlice("zone", ("east",), "east", {"other": "z"}))
    ctx = TaskContext(_entry(), execution, io)
    assert ctx.slice is execution.slice
    assert len(ctx.read("raw_visits")) == 3  # pyright: ignore[reportArgumentType]
    ctx.write("zone_visits", [{"zone": "west", "visits": 9}])
    assert io.properties == {}


def test_a_write_outside_the_slice_is_refused_with_nothing_written() -> None:
    io = InMemoryTableIO({RAW: list(RAW_ROWS), ZONES: list(OLD_ROWS)})
    ctx = TaskContext(_entry(), sliced("east"), io)
    with pytest.raises(ValidationError, match="outside the slice zone"):
        ctx.write("zone_visits", [{"zone": "east", "visits": 1}, {"zone": "west", "visits": 1}])
    assert io.tables[ZONES] == OLD_ROWS
    assert io.writes == []


def test_a_declared_table_without_the_slice_column_is_refused_on_read() -> None:
    io = InMemoryTableIO({RAW: [{"visits": 1}]})
    ctx = TaskContext(_entry(), sliced("east"), io)
    with pytest.raises(ValidationError, match="segment columns zone"):
        ctx.read("raw_visits")
