"""Period slice tables: each run resolves its period, exposes ctx.period and replaces only that slice."""

from __future__ import annotations

import dataclasses
import textwrap
from datetime import date
from typing import TYPE_CHECKING

import pytest

from bricksmith.context import ExecutionContext
from bricksmith.errors import PlanError, StalePlanError, ValidationError
from bricksmith.graph import load_graph
from bricksmith.params import Period
from bricksmith.plan import Plan, build_plan, validate_plan
from bricksmith.runner import InMemoryTableIO, apply_plan
from bricksmith.storage import parse_write_spec, plan_write
from bricksmith.tasks import SliceTable

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

    from bricksmith.graph import TaskGraph

CTX = ExecutionContext(environment="test", parameters={})
TODAY = date(2026, 11, 28)
SCHEMA: dict[str, str] = {"id": "bigint", "closing": "date"}
PROJECT = """
    from bricksmith.tasks import SliceTable, Task


    class Frame:
        def __init__(self, period):
            self.dtypes = [("id", "bigint"), ("closing", "date")]
            self.period = period


    class MonthlySales(SliceTable):
        schema = {"id": "bigint", "closing": "date"}
        partition_by = "closing"
        period = "month_end"

        def build(self, ctx):
            return Frame((ctx.period.start, ctx.period.end, ctx.period.key))


    class DailyVisits(SliceTable):
        schema = {"id": "bigint", "day": "date"}
        cluster_by = ("day",)
        period = "day"
        period_column = "day"
        lag = 2

        def build(self, ctx):
            frame = Frame(ctx.period.key)
            frame.dtypes = [("id", "bigint"), ("day", "date")]
            return frame


    class Lookup(Task):
        outputs = "lookup"
        operations = ("overwrite",)

        def run(self, ctx):
            ctx.write("lookup", ctx.period)
"""


class RecordingIO(InMemoryTableIO):
    def __init__(self) -> None:
        super().__init__()
        self.options: dict[str, Mapping[str, object]] = {}

    def write(
        self, physical: str, data: object, *, operation: str, options: Mapping[str, object] | None = None
    ) -> None:
        super().write(physical, data, operation=operation, options=options)
        self.options[physical] = dict(options or {})


@pytest.fixture
def periods_graph(tmp_path: Path) -> TaskGraph:
    path = tmp_path / "catalogs/main/sales/tables.py"
    path.parent.mkdir(parents=True)
    path.write_text(textwrap.dedent(PROJECT), encoding="utf-8")
    return load_graph(tmp_path)


def periods(plan: Plan) -> dict[str, str | None]:
    return {e.task_id.rsplit(".", 1)[-1]: e.period.key if e.period else None for e in plan.entries}


def test_without_a_period_each_task_shifts_back_its_own_lag_from_today(periods_graph: TaskGraph) -> None:
    plan = build_plan(periods_graph, today=TODAY)
    assert periods(plan) == {"daily_visits": "2026-11-26", "lookup": None, "monthly_sales": "2026-10-31"}
    monthly = plan.entry("main.sales.monthly_sales")
    assert monthly.period == Period("month_end", date(2026, 10, 1), date(2026, 10, 31))
    assert plan.selection.today == "2026-11-28"
    assert not plan.selection.period
    assert monthly.to_dict()["period"] == {"end": "2026-10-31", "start": "2026-10-01", "type": "month_end"}


def test_a_given_period_is_normalised_and_lag_is_not_applied(periods_graph: TaskGraph) -> None:
    plan = build_plan(periods_graph, period=date(2026, 11, 15), today=TODAY)
    assert periods(plan) == {"daily_visits": "2026-11-15", "lookup": None, "monthly_sales": "2026-11-30"}
    assert (plan.selection.period, plan.selection.today) == ("2026-11-15", "")


def test_the_write_replaces_only_the_period_slice(periods_graph: TaskGraph, tmp_path: Path) -> None:
    plan = build_plan(periods_graph, today=TODAY)
    io = RecordingIO()
    report = apply_plan(plan, periods_graph, project_root=tmp_path, execution=CTX, table_io=io)
    assert report.ok
    monthly = next(name for name in io.options if name.endswith("monthly_sales"))
    assert vars(io.tables[monthly])["period"] == (date(2026, 10, 1), date(2026, 10, 31), "2026-10-31")
    options = io.options[monthly]
    assert options["partitions"] == [{"closing": "2026-10-31"}]
    assert "period" not in options
    spec = parse_write_spec(options)
    assert spec.on_empty == "fail"
    write = plan_write(monthly, spec, operation=spec.strategy, input_columns=["id", "closing"], target_columns=None)
    assert "REPLACE WHERE (`closing` = '2026-10-31')" in write.mutating_steps[-1].sql
    daily = next(name for name in io.options if name.endswith("daily_visits"))
    assert io.options[daily]["partitions"] == [{"day": "2026-11-26"}]
    lookup = next(name for name in io.tables if name.endswith("lookup"))
    assert io.tables[lookup] is None


def test_a_range_step_skips_tasks_whose_period_does_not_end_on_it(periods_graph: TaskGraph) -> None:
    plan = build_plan(periods_graph, period=date(2026, 10, 30), period_exact=True)
    actions = {e.task_id.rsplit(".", 1)[-1]: (e.action, e.reason) for e in plan.entries}
    assert actions["monthly_sales"] == ("skip", "no month_end period ends on 2026-10-30")
    assert actions["daily_visits"] == ("run", "selected")
    assert (
        build_plan(periods_graph, period=date(2026, 10, 31), period_exact=True).entry("main.sales.monthly_sales").action
        == "run"
    )


def test_the_plan_round_trips_and_revalidates_with_its_recorded_reference(periods_graph: TaskGraph) -> None:
    plan = build_plan(periods_graph, today=TODAY)
    again = Plan.from_json(plan.to_json())
    assert again == plan
    validate_plan(again, periods_graph)
    with pytest.raises(PlanError, match="fingerprint"):
        Plan.from_json(plan.to_json().replace('"today": "2026-11-28"', '"today": "2026-12-28"'))
    moved = dataclasses.replace(plan, selection=dataclasses.replace(plan.selection, today="2026-12-28"))
    with pytest.raises(StalePlanError):
        validate_plan(moved, periods_graph)


def test_a_project_without_period_tasks_records_no_reference(tmp_path: Path) -> None:
    path = tmp_path / "catalogs/main/sales/plain.py"
    path.parent.mkdir(parents=True)
    path.write_text("from bricksmith.tasks import Task\n\nclass Plain(Task):\n    def run(self, ctx):\n        pass\n")
    selection = build_plan(load_graph(tmp_path), period=TODAY).selection
    assert "period" not in selection.to_dict()
    assert "today" not in selection.to_dict()


def test_period_declaration_rules() -> None:
    class Monthly(SliceTable):
        schema = SCHEMA
        partition_by = "closing"
        period = "quarter_end"
        lag = 0

    assert Monthly.declaration.options["period"] == {"column": "closing", "lag": 0, "type": "quarter_end"}
    assert "partitions" not in Monthly.declaration.options

    class Plain(SliceTable):
        schema = SCHEMA
        partition_by = "closing"

    assert not {"period", "lag", "period_column"} & set(Plain.declaration.options)


@pytest.mark.parametrize(
    ("attributes", "message"),
    [
        ({"partition_by": "closing", "period": "monthly"}, "period must be one of"),
        ({"partition_by": "closing", "period": "day", "lag": -1}, "lag must be a non-negative integer"),
        ({"cluster_by": ("closing",), "period": "day"}, "period_column is required"),
        ({"partition_by": ("id", "closing"), "period": "day", "period_column": "closing"}, "alone"),
        ({"cluster_by": ("closing",), "period": "day", "period_column": "missing"}, "not in schema"),
        ({"partition_by": "closing", "period_column": "closing"}, "period_column needs period"),
        (
            {"schema": {"id": "bigint", "closing": "string"}, "partition_by": "closing", "period": "day"},
            "must be declared as date in schema, got 'string'",
        ),
        (
            {"schema": {"id": "bigint", "closing": {"type": "timestamp"}}, "partition_by": "closing", "period": "day"},
            "must be declared as date in schema, got 'timestamp'",
        ),
        (
            {"partition_by": "closing", "period": "day", "partitions": ({"closing": "2026-01-01"},)},
            "do not also declare partitions",
        ),
    ],
)
def test_invalid_period_declarations(attributes: dict[str, object], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        type("Bad", (SliceTable,), {"schema": SCHEMA, **attributes})
