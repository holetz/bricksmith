"""Staged runs: every write lands on a staging table seeded from its consumed table, and later tasks read it."""

from __future__ import annotations

import textwrap
from typing import TYPE_CHECKING

from bricksmith.context import ExecutionContext, resolve_context
from bricksmith.graph import load_graph
from bricksmith.plan import build_plan
from bricksmith.runner import InMemoryTableIO, apply_plan
from bricksmith.runner.report import BLOCKED, FAILED, NOT_RUN
from bricksmith.slicing import ExecutionSlice
from bricksmith.staging import StagingRule

if TYPE_CHECKING:
    from pathlib import Path

    from bricksmith.graph import TaskGraph
    from bricksmith.plan import Plan

PROJECT = """
    from bricksmith.tasks import OverwriteTable


    class Rows(list):
        dtypes = [("zone", "string"), ("visits", "bigint")]


    class RawVisits(OverwriteTable):
        schema = {"zone": "string", "visits": "bigint"}

        def build(self, ctx):
            return Rows([{"zone": "east", "visits": 1}, {"zone": "west", "visits": 2}])


    class ZoneVisits(OverwriteTable):
        schema = {"zone": "string", "visits": "bigint"}
        reads = ("raw_visits",)

        def build(self, ctx):
            return Rows({"zone": row["zone"], "visits": row["visits"] * 10} for row in ctx.read("raw_visits"))
"""
RAW, ZONES = "main.web.raw_visits", "main.web.zone_visits"
RULE = StagingRule()
RAW_STAGED, ZONES_STAGED = RULE.name(RAW), RULE.name(ZONES)
CONSUMED_RAW = [{"zone": "east", "visits": 7}, {"zone": "west", "visits": 8}, {"zone": "north", "visits": 9}]
CONSUMED_ZONES = [{"zone": "east", "visits": 0}, {"zone": "west", "visits": 0}, {"zone": "north", "visits": 0}]


def graph_of(root: Path) -> TaskGraph:
    path = root / "catalogs/main/web/tables.py"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(PROJECT), encoding="utf-8")
    return load_graph(root)


def staged_plan(graph: TaskGraph) -> Plan:
    plan = build_plan(graph, roots=[ZONES], staging=RULE)
    assert not plan.errors
    return plan


def consumed() -> InMemoryTableIO:
    return InMemoryTableIO({RAW: [dict(r) for r in CONSUMED_RAW], ZONES: [dict(r) for r in CONSUMED_ZONES]})


def by_zone(table: object) -> list[dict[str, object]]:
    assert isinstance(table, list)
    rows: list[dict[str, object]] = list(table)  # pyright: ignore[reportUnknownArgumentType]
    return sorted(rows, key=lambda row: str(row["zone"]))


def test_a_staged_run_leaves_every_consumed_table_as_it_was(tmp_path: Path) -> None:
    graph = graph_of(tmp_path)
    io = consumed()
    report = apply_plan(
        staged_plan(graph), graph, project_root=tmp_path, execution=ExecutionContext(environment="test"), table_io=io
    )
    assert report.ok, report.to_dict()
    assert io.tables[RAW] == CONSUMED_RAW
    assert io.tables[ZONES] == CONSUMED_ZONES
    assert {physical for physical, _ in io.writes} == {RAW_STAGED, ZONES_STAGED}
    assert io.staged == [(RAW, RAW_STAGED), (ZONES, ZONES_STAGED)]


def test_a_later_task_reads_the_staging_table_of_its_producer(tmp_path: Path) -> None:
    graph = graph_of(tmp_path)
    io = consumed()
    apply_plan(
        staged_plan(graph), graph, project_root=tmp_path, execution=ExecutionContext(environment="test"), table_io=io
    )
    assert RAW_STAGED in io.reads
    assert RAW not in io.reads
    assert by_zone(io.tables[ZONES_STAGED]) == [{"zone": "east", "visits": 10}, {"zone": "west", "visits": 20}]


def test_a_staging_table_starts_as_a_copy_so_a_narrow_write_keeps_the_other_rows(tmp_path: Path) -> None:
    graph = graph_of(tmp_path)
    plan = build_plan(graph, roots=[ZONES], upstream=False, partial=True, staging=RULE)
    io = consumed()
    io.tables[ZONES_STAGED] = [{"zone": "left", "visits": 99}]  # an earlier staged run's leftovers
    execution = ExecutionContext(
        environment="test",
        slice=ExecutionSlice("zone", ("east",), "east", {"raw_visits": "zone", "zone_visits": "zone"}),
    )
    report = apply_plan(plan, graph, project_root=tmp_path, execution=execution, table_io=io)
    assert report.ok, report.to_dict()
    assert by_zone(io.tables[ZONES_STAGED]) == [
        {"zone": "east", "visits": 70},
        {"zone": "north", "visits": 0},
        {"zone": "west", "visits": 0},
    ]
    assert io.tables[ZONES] == CONSUMED_ZONES
    assert io.reads == [RAW]  # the producer did not run: the read stays on the consumed table
    assert io.properties[ZONES_STAGED]["bricksmith.slice.values"] == "east"


def test_a_missing_consumed_table_drops_the_staging_table_first() -> None:
    io = InMemoryTableIO({ZONES_STAGED: [{"zone": "left", "visits": 99}]})
    io.properties[ZONES_STAGED] = {"k": "v"}
    io.stage(ZONES, ZONES_STAGED)
    assert ZONES_STAGED not in io.tables
    assert ZONES_STAGED not in io.properties


def test_a_backend_without_stage_fails_the_task_and_blocks_its_dependents(tmp_path: Path) -> None:
    class NoStage:
        def __init__(self) -> None:
            self.inner = consumed()

        def read(self, physical: str) -> object:
            return self.inner.read(physical)

        def write(self, physical: str, data: object, *, operation: str, options: object = None) -> None:  # noqa: ARG002
            self.inner.write(physical, data, operation=operation)

    graph = graph_of(tmp_path)
    backend = NoStage()
    report = apply_plan(
        staged_plan(graph),
        graph,
        project_root=tmp_path,
        execution=ExecutionContext(environment="test"),
        table_io=backend,
    )
    states = {r.task_id: (r.state, r.reason) for r in report.results}
    assert states[RAW] == (FAILED, "staging failed")
    assert states[ZONES][0] == BLOCKED
    failed = next(r for r in report.results if r.task_id == RAW)
    assert failed.error is not None
    assert "cannot stage" in failed.error["message"]
    assert backend.inner.writes == []


def test_a_failing_seed_fails_the_task_before_it_writes(tmp_path: Path) -> None:
    class BrokenStage(InMemoryTableIO):
        def stage(self, source: str, staging: str) -> None:  # noqa: ARG002 - the interface
            msg = f"no permission to create {staging}"
            raise PermissionError(msg)

    graph = graph_of(tmp_path)
    io = BrokenStage({RAW: list(CONSUMED_RAW)})
    report = apply_plan(
        staged_plan(graph), graph, project_root=tmp_path, execution=ExecutionContext(environment="test"), table_io=io
    )
    assert report.results[0].state == FAILED
    assert io.writes == []


def test_a_dry_run_lists_staged_effects_and_seeds_nothing(tmp_path: Path) -> None:
    graph = graph_of(tmp_path)
    io = consumed()
    report = apply_plan(
        staged_plan(graph),
        graph,
        project_root=tmp_path,
        execution=ExecutionContext(environment="test"),
        table_io=io,
        dry_run=True,
    )
    assert io.staged == []
    assert io.writes == []
    assert {r.state for r in report.results} == {NOT_RUN}
    assert {w[0] for r in report.results for w in r.writes} == {RAW_STAGED, ZONES_STAGED}


SLICED_PROJECT = """
    from bricksmith.tasks import OverwriteTable


    class Rows(list):
        dtypes = [("zone", "string"), ("visits", "bigint")]


    class RawVisits(OverwriteTable):
        schema = {"zone": "string", "visits": "bigint"}

        def build(self, ctx):
            rows = [{"zone": "east", "visits": 1}, {"zone": "west", "visits": 2}]
            return Rows(r for r in rows if r["zone"] in ctx.slice.values)


    class ZoneVisits(OverwriteTable):
        schema = {"zone": "string", "visits": "bigint"}
        reads = ("raw_visits",)

        def build(self, ctx):
            return Rows({"zone": row["zone"], "visits": row["visits"] * 10} for row in ctx.read("raw_visits"))
"""


def test_slice_tables_declared_by_consumed_physical_name_still_narrow_a_staged_run(tmp_path: Path) -> None:
    path = tmp_path / "catalogs/main/web/tables.py"
    path.parent.mkdir(parents=True)
    path.write_text(textwrap.dedent(SLICED_PROJECT), encoding="utf-8")
    (tmp_path / "bricksmith.toml").write_text('[targets.dev]\ncatalog_prefix = "dev_"\n', encoding="utf-8")
    graph = load_graph(tmp_path, context=resolve_context(target="dev", environ={}))
    raw, zones = "dev_main.web.raw_visits", "dev_main.web.zone_visits"
    plan = build_plan(graph, roots=[ZONES], staging=RULE)
    assert not plan.errors
    io = InMemoryTableIO({raw: [dict(r) for r in CONSUMED_RAW], zones: [dict(r) for r in CONSUMED_ZONES]})
    declared = {raw: "zone", zones: "zone"}  # by consumed physical name, not by logical name
    execution = ExecutionContext(environment="test", slice=ExecutionSlice("zone", ("east",), "east", declared))
    report = apply_plan(plan, graph, project_root=tmp_path, execution=execution, table_io=io)
    assert report.ok, report.to_dict()
    assert by_zone(io.tables[RULE.name(zones)]) == [
        {"zone": "east", "visits": 10},
        {"zone": "north", "visits": 0},
        {"zone": "west", "visits": 0},
    ]
    assert io.properties[RULE.name(zones)]["bricksmith.slice.values"] == "east"
    assert io.tables[raw] == CONSUMED_RAW
    assert io.tables[zones] == CONSUMED_ZONES
