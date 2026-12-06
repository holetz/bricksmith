"""Period backfill controls: declared start, presence skipping, batching and the gap report."""

from __future__ import annotations

import textwrap
from datetime import date
from typing import TYPE_CHECKING

import pytest

from bricksmith.errors import ValidationError
from bricksmith.graph import load_graph
from bricksmith.plan import build_plan
from bricksmith.tasks import SliceTable

if TYPE_CHECKING:
    from pathlib import Path

    from bricksmith.graph import TaskGraph

PROJECT = """
    from bricksmith.tasks import SliceTable, Task


    class Frame:
        dtypes = [("id", "bigint"), ("closing", "date")]


    class MonthlySales(SliceTable):
        schema = {"id": "bigint", "closing": "date"}
        partition_by = "closing"
        period = "month_end"
        period_start = "2026-03-15"

        def build(self, ctx):
            return Frame()
"""
MONTHLY = "main.sales.monthly_sales"


def write_project(root: Path, source: str = PROJECT) -> Path:
    path = root / "catalogs/main/sales/tables.py"
    path.parent.mkdir(parents=True)
    path.write_text(textwrap.dedent(source), encoding="utf-8")
    return root


@pytest.fixture
def graph(tmp_path: Path) -> TaskGraph:
    return load_graph(write_project(tmp_path))


def test_a_period_before_the_declared_start_is_refused(graph: TaskGraph) -> None:
    plan = build_plan(graph, period=date(2026, 2, 10))
    assert [i.code for i in plan.errors] == ["period_before_start"]
    message = plan.errors[0].message
    assert "2026-02-28" in message
    assert "2026-03-15" in message


def test_the_period_that_contains_the_start_is_allowed(graph: TaskGraph) -> None:
    assert not build_plan(graph, period=date(2026, 3, 20)).errors
    assert not build_plan(graph, period=date(2026, 4, 20)).errors


def test_a_default_period_before_the_start_is_refused(graph: TaskGraph) -> None:
    assert [i.code for i in build_plan(graph, today=date(2026, 3, 20)).errors] == ["period_before_start"]
    assert not build_plan(graph, today=date(2026, 5, 2)).errors


def test_a_range_step_that_skips_the_task_is_not_refused(graph: TaskGraph) -> None:
    plan = build_plan(graph, period=date(2026, 2, 10), period_exact=True)
    assert not plan.errors


def test_the_start_travels_in_the_declared_period(graph: TaskGraph) -> None:
    options = build_plan(graph, period=date(2026, 4, 1)).entry(MONTHLY).targets[0].options
    assert options["partitions"] == [{"closing": "2026-04-30"}]
    node = graph.task(MONTHLY)
    assert node.metadata["period"] == {"column": "closing", "lag": 1, "start": "2026-03-15", "type": "month_end"}


@pytest.mark.parametrize(
    ("attributes", "message"),
    [
        ({"partition_by": "closing", "period": "day", "period_start": "March"}, "period_start"),
        ({"partition_by": "closing", "period": "day", "period_start": "2026-13-01"}, "period_start"),
        ({"partition_by": "closing", "period_start": "2026-03-01"}, "period_start needs period"),
    ],
)
def test_an_invalid_period_start_is_refused_at_declaration(attributes: dict[str, object], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        type("Bad", (SliceTable,), {"schema": {"id": "bigint", "closing": "date"}, **attributes})
