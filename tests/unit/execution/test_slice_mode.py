"""How a task behaves under an execution slice: the declaration, its validation and the plan that shows it."""

from __future__ import annotations

import textwrap
from typing import TYPE_CHECKING

import pytest

from bricksmith.context import ExecutionContext
from bricksmith.errors import ValidationError
from bricksmith.graph import load_graph
from bricksmith.plan import PlanEntry, build_plan
from bricksmith.runner import InMemoryTableIO, apply_plan
from bricksmith.runner.report import RunReport
from bricksmith.runner.service import run_summary
from bricksmith.slicing import ExecutionSlice
from bricksmith.tasks.declaration import SLICE_MODES, make_declaration

if TYPE_CHECKING:
    from pathlib import Path

TABLES = """
    from bricksmith.tasks import OverwriteTable


    class Raw(OverwriteTable):
        slice_mode = "sliceable"
        schema = {"zone": "string"}

        def build(self, ctx):
            return []


    class Totals(OverwriteTable):
        slice_mode = "combines-partitions"
        schema = {"zone": "string"}
        reads = ("raw",)

        def build(self, ctx):
            return []


    class Lookup(OverwriteTable):
        schema = {"zone": "string"}

        def build(self, ctx):
            return []
"""
SLICE = """
    [slice]
    dimension = "zone"

    [slice.tables]
    raw = "zone"
"""
ROOT = "main.web"


def project(root: Path, *, sliced: bool) -> Path:
    path = root / "catalogs/main/web/tables.py"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(TABLES), encoding="utf-8")
    (root / "bricksmith.toml").write_text(textwrap.dedent(SLICE) if sliced else "", encoding="utf-8")
    return root


@pytest.mark.parametrize("mode", SLICE_MODES)
def test_a_declared_mode_is_kept(mode: str) -> None:
    assert make_declaration("table", "task", {"slice_mode": mode}).slice_mode == mode


def test_a_task_without_a_mode_is_undeclared() -> None:
    assert make_declaration("table", "task", {}).slice_mode == ""
    assert make_declaration("table", "task", {"slice_mode": None}).slice_mode == ""


@pytest.mark.parametrize("value", ["slicable", "", 3, True])
def test_any_other_mode_is_refused(value: object) -> None:
    with pytest.raises(ValidationError, match="slice_mode must be one of"):
        make_declaration("table", "task", {"slice_mode": value})


def test_a_project_with_a_slice_requires_the_mode_on_every_enabled_task(tmp_path: Path) -> None:
    graph = load_graph(project(tmp_path, sliced=True))
    found = [d for d in graph.diagnostics if d.code == "slice_undeclared"]
    assert [d.subject for d in found] == [f"{ROOT}.lookup"]
    assert "combines-partitions" in found[0].message


def test_a_project_without_a_slice_validates_nothing(tmp_path: Path) -> None:
    graph = load_graph(project(tmp_path, sliced=False))
    assert not [d for d in graph.diagnostics if d.code == "slice_undeclared"]


def test_the_mode_reaches_the_graph_and_the_plan(tmp_path: Path) -> None:
    graph = load_graph(project(tmp_path, sliced=False))
    assert {n.name: n.slice_mode for n in graph.tasks} == {
        "raw": "sliceable",
        "totals": "combines-partitions",
        "lookup": "",
    }
    plan = build_plan(graph)
    modes = {e.task_id: e.slice_mode for e in plan.entries}
    assert modes == {f"{ROOT}.raw": "sliceable", f"{ROOT}.totals": "combines-partitions", f"{ROOT}.lookup": ""}
    for entry in plan.entries:
        assert PlanEntry.from_dict(entry.to_dict()) == entry


def test_an_undeclared_task_leaves_the_serialized_plan_unchanged(tmp_path: Path) -> None:
    graph = load_graph(project(tmp_path, sliced=False))
    entries = {e.task_id: e.to_dict() for e in build_plan(graph).entries}
    assert "slice_mode" not in entries[f"{ROOT}.lookup"]
    assert entries[f"{ROOT}.totals"]["slice_mode"] == "combines-partitions"


MODES_PROJECT = """
    from bricksmith.tasks import OverwriteTable


    class Rows(list):
        dtypes = [("zone", "string"), ("visits", "bigint")]


    class RawVisits(OverwriteTable):
        slice_mode = "sliceable"
        schema = {"zone": "string", "visits": "bigint"}

        def build(self, ctx):
            return Rows()


    class SliceVisits(OverwriteTable):
        slice_mode = "sliceable"
        schema = {"zone": "string", "visits": "bigint"}
        reads = ("raw_visits",)

        def build(self, ctx):
            return Rows(dict(row) for row in ctx.read("raw_visits"))


    class AllVisits(OverwriteTable):
        slice_mode = "combines-partitions"
        schema = {"zone": "string", "visits": "bigint"}
        reads = ("raw_visits",)

        def build(self, ctx):
            return Rows(dict(row) for row in ctx.read("raw_visits"))


    class OtherVisits(OverwriteTable):
        slice_mode = "not-applicable"
        schema = {"zone": "string", "visits": "bigint"}
        reads = ("raw_visits",)

        def build(self, ctx):
            return Rows(dict(row) for row in ctx.read("raw_visits"))
"""
RAW = "main.web.raw_visits"
RAW_ROWS = [{"zone": "east", "visits": 1}, {"zone": "west", "visits": 2}]
SLICE_TABLES = {"raw_visits": "zone", "slice_visits": "zone", "all_visits": "zone", "other_visits": "zone"}


def run(tmp_path: Path, selection: tuple[str, ...]) -> tuple[RunReport, InMemoryTableIO]:
    path = tmp_path / "catalogs/main/web/tables.py"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(MODES_PROJECT), encoding="utf-8")
    graph = load_graph(tmp_path)
    plan = build_plan(graph, partial=True, upstream=False, roots=["*.slice_visits", "*.all_visits", "*.other_visits"])
    assert not plan.errors
    chosen = ExecutionSlice("zone", selection, ",".join(selection) or "all", SLICE_TABLES)
    io = InMemoryTableIO({RAW: list(RAW_ROWS)})
    report = apply_plan(
        plan, graph, project_root=tmp_path, execution=ExecutionContext(environment="test", slice=chosen), table_io=io
    )
    assert report.ok, report.to_dict()
    return report, io


def test_only_a_sliceable_task_reads_the_slice(tmp_path: Path) -> None:
    _, io = run(tmp_path, ("east",))
    assert io.tables["main.web.slice_visits"] == [{"zone": "east", "visits": 1}]
    assert io.tables["main.web.all_visits"] == RAW_ROWS
    assert io.tables["main.web.other_visits"] == RAW_ROWS
    assert "main.web.all_visits" not in io.properties
    assert "main.web.slice_visits" in io.properties


def test_the_report_marks_a_combining_task_under_a_slice(tmp_path: Path) -> None:
    report, _ = run(tmp_path, ("east",))
    marked = {r.task_id for r in report.results if not r.representative}
    assert marked == {"main.web.all_visits"}
    assert RunReport.from_json(report.to_json()) == report
    results = {r["task_id"]: r for r in report.to_dict()["results"]}  # pyright: ignore[reportIndexIssue,reportGeneralTypeIssues]
    assert results["main.web.all_visits"]["representative"] is False
    assert "representative" not in results["main.web.slice_visits"]
    assert "not representative" in run_summary(report)


def test_a_full_run_marks_nothing(tmp_path: Path) -> None:
    report, _ = run(tmp_path, ())
    assert all(r.representative for r in report.results)
    assert "not representative" not in run_summary(report)
