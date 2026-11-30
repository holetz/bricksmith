"""MetricView sources named as logical task outputs resolve to the physical name of the run's environment."""

from __future__ import annotations

import textwrap
from typing import TYPE_CHECKING

import pytest

from bricksmith.context import ExecutionContext
from bricksmith.errors import ValidationError
from bricksmith.graph import load_graph
from bricksmith.plan import build_plan
from bricksmith.runner import InMemoryTableIO, apply_plan
from bricksmith.storage import parse_write_spec, plan_write
from bricksmith.tasks import MetricView

if TYPE_CHECKING:
    from pathlib import Path

FILES = {
    "catalogs/main/sales/orders.py": """
        from bricksmith.tasks import Task

        class Orders(Task):
            def run(self, ctx):
                ctx.write("orders", ["row"])
    """,
    "catalogs/main/sales/customers.py": """
        from bricksmith.tasks import Task

        class Customers(Task):
            def run(self, ctx):
                ctx.write("customers", ["row"])
    """,
    "catalogs/main/sales/revenue.py": """
        from bricksmith.tasks import MetricView

        class Revenue(MetricView):
            source_output = "orders"
            joins = ({"name": "customer", "output": "customers", "on": "source.cid = customer.id"},)
            measures = {"revenue": "SUM(amount)"}
    """,
}


def _project(root: Path) -> Path:
    for relative, text in FILES.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(text), encoding="utf-8")
    return root


def test_the_outputs_become_reads_without_repeating_them(tmp_path: Path) -> None:
    graph = load_graph(_project(tmp_path))
    edges = {(e.reference, e.producer) for e in graph.edges if e.consumer == "main.sales.revenue"}
    assert edges == {("orders", "main.sales.orders"), ("customers", "main.sales.customers")}


def test_the_run_writes_the_physical_sources_of_the_environment(tmp_path: Path) -> None:
    context = ExecutionContext(environment="dev", catalogs={"main": "dev_main"})
    graph = load_graph(_project(tmp_path), context=context)
    plan = build_plan(graph, roots=["main.sales.revenue"])
    io = InMemoryTableIO()
    apply_plan(plan, graph, project_root=tmp_path, execution=context, table_io=io)
    resolved = io.tables["dev_main.sales.revenue"]
    assert resolved == {"source": "dev_main.sales.orders", "joins": {"customer": "dev_main.sales.customers"}}
    options = plan.entry("main.sales.revenue").targets[0].options
    spec = parse_write_spec(options)
    steps = plan_write("dev_main.sales.revenue", spec, operation=spec.strategy, statement=resolved).mutating_steps
    assert 'source: "dev_main.sales.orders"' in steps[0].sql
    assert 'source: "dev_main.sales.customers"' in steps[0].sql
    assert '"main.sales' not in steps[0].sql


def test_a_literal_source_is_unchanged() -> None:
    plan = type("L", (MetricView,), {"source": "ext.raw.t", "measures": {"n": "COUNT(1)"}})
    spec = parse_write_spec(plan.declaration.options)
    sql = plan_write("c.s.v", spec, operation=spec.strategy).mutating_steps[0].sql
    assert 'source: "ext.raw.t"' in sql
    assert plan.declaration.reads == ()


@pytest.mark.parametrize(
    ("attributes", "message"),
    [
        ({"source": "t", "source_output": "o", "measures": {"n": "COUNT(1)"}}, "not both"),
        ({"source_output": " ", "measures": {"n": "COUNT(1)"}}, "source_output must be non-empty text"),
        (
            {"source": "t", "measures": {"n": "COUNT(1)"}, "joins": ({"name": "c", "output": "", "on": "x"},)},
            "join output must be non-empty text",
        ),
    ],
)
def test_invalid_output_declarations_fail_at_class_creation(attributes: dict[str, object], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        type("Broken", (MetricView,), attributes)
