"""Segment reruns: period slices limited to selected values, filtered reads and the partial-period ledger."""

from __future__ import annotations

import textwrap
from datetime import date
from typing import TYPE_CHECKING

import pytest

from bricksmith.errors import ValidationError
from bricksmith.graph import load_graph
from bricksmith.plan import Plan, build_batch_plan, build_plan
from bricksmith.storage.plan import plan_write
from bricksmith.storage.spec import parse_write_spec

if TYPE_CHECKING:
    from pathlib import Path

    from bricksmith.graph import TaskGraph

PROJECT = """
    from bricksmith.tasks import OverwriteTable, SliceTable


    class Stores(OverwriteTable):
        schema = {"store": "string", "region": "string"}

        def build(self, ctx):
            return []


    class DailyVisits(SliceTable):
        schema = {"day": "date", "region": "string", "channel": "string", "visits": "bigint"}
        partition_by = "day"
        period = "month_end"

        def build(self, ctx):
            return ctx.rows


    class MonthlyTotals(SliceTable):
        schema = {"month": "date", "visits": "bigint"}
        partition_by = "month"
        period = "month_end"
        reads = ("daily_visits",)

        def build(self, ctx):
            return []
"""
VISITS = "main.web.daily_visits"
TOTALS = "main.web.monthly_totals"
STORES = "main.web.stores"
APRIL = date(2026, 4, 15)


def write_project(root: Path, source: str = PROJECT) -> Path:
    path = root / "catalogs/main/web/tables.py"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(source), encoding="utf-8")
    return root


@pytest.fixture
def graph(tmp_path: Path) -> TaskGraph:
    return load_graph(write_project(tmp_path))


def test_a_segment_rerun_limits_the_period_slice_to_the_selected_values(graph: TaskGraph) -> None:
    plan = build_plan(graph, roots=[VISITS], period=APRIL, segments={"region": ("north", "south")})
    assert not plan.errors
    entry = plan.entry(VISITS)
    assert entry.targets[0].options["partitions"] == [
        {"day": "2026-04-30", "region": "north"},
        {"day": "2026-04-30", "region": "south"},
    ]
    assert entry.segments == (("region", ("north", "south")),)
    assert plan.to_dict()["selection"]["segments"] == {"region": ["north", "south"]}  # pyright: ignore[reportIndexIssue]
    assert entry.to_dict()["segments"] == {"region": ["north", "south"]}


def test_several_dimensions_give_one_slice_per_combination(graph: TaskGraph) -> None:
    segments = {"channel": ("web",), "region": ("north", "south")}
    options = build_plan(graph, roots=[VISITS], period=APRIL, segments=segments).entry(VISITS).targets[0].options
    assert options["partitions"] == [
        {"channel": "web", "day": "2026-04-30", "region": "north"},
        {"channel": "web", "day": "2026-04-30", "region": "south"},
    ]


def test_a_plan_without_segments_is_unchanged(graph: TaskGraph) -> None:
    plan = build_plan(graph, roots=[VISITS], period=APRIL)
    assert plan.entry(VISITS).targets[0].options["partitions"] == [{"day": "2026-04-30"}]
    assert "segments" not in plan.to_dict()["selection"]  # pyright: ignore[reportOperatorIssue]
    assert "segments" not in plan.entry(VISITS).to_dict()


def test_segments_change_the_fingerprint_and_round_trip(graph: TaskGraph) -> None:
    whole = build_plan(graph, roots=[VISITS], period=APRIL)
    part = build_plan(graph, roots=[VISITS], period=APRIL, segments={"region": ("north",)})
    assert whole.fingerprint != part.fingerprint
    again = Plan.from_json(part.to_json())
    assert again.fingerprint == part.fingerprint
    assert again.selection.segments == (("region", ("north",)),)
    assert again.entry(VISITS).segments == (("region", ("north",)),)


def test_a_period_task_without_the_dimension_is_refused(graph: TaskGraph) -> None:
    plan = build_plan(graph, roots=[TOTALS], period=APRIL, segments={"region": ("north",)})
    codes = [i.code for i in plan.errors]
    assert codes == ["segment_column_missing"]
    assert TOTALS in plan.errors[0].message
    assert "region" in plan.errors[0].message


def test_a_segment_selection_without_a_period_task_is_refused(graph: TaskGraph) -> None:
    plan = build_plan(graph, roots=[STORES], segments={"region": ("north",)})
    assert [i.code for i in plan.errors] == ["segment_without_period_task"]


def test_a_task_without_a_period_runs_whole_in_a_segment_run(graph: TaskGraph) -> None:
    plan = build_plan(graph, roots=[STORES, VISITS], period=APRIL, segments={"region": ("north",)})
    assert not plan.errors
    assert plan.entry(STORES).segments == ()
    assert "partitions" not in plan.entry(STORES).targets[0].options


def test_a_batch_plan_keeps_the_segments_on_each_period(graph: TaskGraph) -> None:
    plan = build_batch_plan(
        graph, [date(2026, 3, 31), date(2026, 4, 30)], roots=[VISITS], segments={"region": ("north",)}
    )
    assert plan.selection.segments == (("region", ("north",)),)
    slices = [e.targets[0].options["partitions"] for e in plan.to_run]
    assert slices == [[{"day": "2026-03-31", "region": "north"}], [{"day": "2026-04-30", "region": "north"}]]


def test_replanning_keeps_the_segments(graph: TaskGraph) -> None:
    from bricksmith.plan.build import plan_again  # noqa: PLC0415 - the function under test

    plan = build_plan(graph, roots=[VISITS], period=APRIL, segments={"region": ("north",)})
    assert plan_again(plan, graph).fingerprint == plan.fingerprint


def test_listed_partitions_may_name_columns_beyond_the_layout() -> None:
    options = {
        "write": "replace_partitions",
        "partition_by": "day",
        "partitions": [{"day": "2026-04-30", "region": "north"}, {"day": "2026-04-30", "region": "south"}],
    }
    spec = parse_write_spec(options)
    assert spec.partitions == (
        (("day", "2026-04-30"), ("region", "north")),
        (("day", "2026-04-30"), ("region", "south")),
    )
    plan = plan_write(
        "main.web.daily_visits",
        spec,
        operation="replace_partitions",
        input_columns=["day", "region"],
        target_columns=["day", "region"],
    )
    sql = " ".join(step.sql for step in plan.steps)
    assert "`region` = 'north'" in sql
    assert "`region` = 'south'" in sql


def test_listed_partitions_must_still_name_the_layout_columns() -> None:
    options = {"write": "replace_partitions", "partition_by": "day", "partitions": [{"region": "north"}]}
    with pytest.raises(ValidationError, match="every partition_by column"):
        parse_write_spec(options)
