"""MetricView: typed source, dimensions, measures, filter and joins rendered into the metric view body."""

from __future__ import annotations

from types import SimpleNamespace
from typing import ClassVar

import pytest

from bricksmith.errors import ValidationError
from bricksmith.storage import SparkTableIO, UnsupportedError, parse_write_spec, plan_write
from bricksmith.tasks import MetricView

BODY = """version: 1.1
source: "main.sales.orders"
filter: "status <> 'void'"
joins:
  - name: "customer"
    source: "main.sales.customers"
    on: "source.customer_id = customer.id"
dimensions:
  - name: "day"
    expr: "order_date"
  - name: "region"
    expr: "customer.region"
    comment: "billing region"
measures:
  - name: "revenue"
    expr: "SUM(amount)"
  - name: "orders"
    expr: "COUNT(1)"
"""


class Revenue(MetricView):
    reads = "orders"
    source = "main.sales.orders"
    filter = "status <> 'void'"
    joins: ClassVar = (
        {"name": "customer", "source": "main.sales.customers", "on": "source.customer_id = customer.id"},
    )
    dimensions: ClassVar = {"day": "order_date", "region": {"expr": "customer.region", "comment": "billing region"}}
    measures: ClassVar = {"revenue": "SUM(amount)", "orders": "COUNT(1)"}


class Spark:
    def __init__(self, error: Exception | None = None) -> None:
        self.statements: list[str] = []
        self.error = error
        self.catalog = SimpleNamespace(tableExists=lambda _name: False)

    def sql(self, statement: str) -> object:
        self.statements.append(statement)
        if self.error is not None:
            raise self.error
        return None


def test_attributes_keep_their_order_and_render_the_body() -> None:
    declaration = Revenue.declaration
    assert declaration.kind == "metric_view"
    assert [d["name"] for d in declaration.options["dimensions"]] == ["day", "region"]  # type: ignore[index, union-attr]
    spec = parse_write_spec(declaration.options)
    plan = plan_write("main.sales.revenue", spec, operation=spec.strategy)
    assert [step.sql for step in plan.mutating_steps] == [
        f"CREATE OR REPLACE VIEW `main`.`sales`.`revenue` WITH METRICS LANGUAGE YAML AS $$\n{BODY}$$"
    ]


def test_run_writes_the_metric_view_through_the_context() -> None:
    writes: list[tuple[str, object]] = []
    ctx = SimpleNamespace(
        entry=SimpleNamespace(targets=[SimpleNamespace(name="main.sales.revenue")]),
        write=lambda name, data: writes.append((name, data)),
    )
    Revenue().run(ctx)  # type: ignore[arg-type]
    assert writes == [("main.sales.revenue", None)]


def test_spark_io_runs_the_rendered_statement_and_reports_unsupported_workspaces() -> None:
    spark = Spark()
    SparkTableIO(spark).write("main.sales.revenue", None, operation="metric_view", options=Revenue.declaration.options)
    assert spark.statements[-1].startswith("CREATE OR REPLACE VIEW `main`.`sales`.`revenue` WITH METRICS")
    refused = Spark(RuntimeError("METRIC_VIEW is not supported in this workspace"))
    with pytest.raises(UnsupportedError, match="metric views are not supported here"):
        SparkTableIO(refused).write(
            "main.sales.revenue", None, operation="metric_view", options=Revenue.declaration.options
        )


@pytest.mark.parametrize(
    ("attributes", "message"),
    [
        ({"measures": {"n": "COUNT(1)"}}, "metric view source must be non-empty text"),
        ({"source": "t"}, "at least one measure"),
        ({"source": "t", "measures": {"n": "COUNT(1)"}, "dimensions": {"n": "x"}}, "must be unique"),
        ({"source": "t", "measures": {"bad name": "COUNT(1)"}}, "measures name must be a plain column name"),
        ({"source": "t", "measures": {"n": {"expr": "COUNT(1)", "unit": "x"}}}, "takes only name, expr and comment"),
        ({"source": "t", "measures": {"n": "COUNT(1)"}, "joins": ({"name": "c", "source": "s"},)}, "joins must be"),
        ({"source": "t", "measures": {"n": "COUNT(1)"}, "filter": " "}, "filter must be non-empty text"),
    ],
)
def test_invalid_metric_views_fail_when_the_class_is_created(attributes: dict[str, object], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        type("Broken", (MetricView,), attributes)
