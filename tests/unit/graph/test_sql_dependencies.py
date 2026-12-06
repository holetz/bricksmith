"""SQL objects take part in the graph: undeclared reads, hard-coded names and ``{{ref:...}}`` placeholders."""

from __future__ import annotations

import textwrap
from typing import TYPE_CHECKING

from bricksmith.context import ExecutionContext
from bricksmith.graph import load_graph

if TYPE_CHECKING:
    from pathlib import Path

    from bricksmith.graph.model import TaskGraph

ORDERS = """
    from bricksmith.tasks import Task

    class Orders(Task):
        def run(self, ctx):
            ctx.write("orders", ["row"])
"""


def graph_of(root: Path, files: dict[str, str], context: ExecutionContext | None = None) -> TaskGraph:
    for relative, text in {"catalogs/main/sales/orders.py": ORDERS, **files}.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(text), encoding="utf-8")
    return load_graph(root, context=context)


def view(body: str, header: str = "") -> str:
    return f"""
        from bricksmith.tasks import View

        class Open(View):
            {header}
            def build(self, ctx):
                return {body}
    """


def codes(graph: TaskGraph, consumer: str = "main.sales.open") -> dict[str, str]:
    return {d.code: d.severity for d in graph.diagnostics if consumer in d.subject}


def test_an_undeclared_read_is_an_error_and_still_orders_the_graph(tmp_path: Path) -> None:
    graph = graph_of(tmp_path, {"catalogs/main/sales/open.py": view('"SELECT * FROM main.sales.orders"')})
    assert codes(graph) == {"sql_undeclared_read": "error"}
    assert graph.predecessors("main.sales.open") == ("main.sales.orders",)
    inferred = [e for e in graph.edges if e.consumer == "main.sales.open"]
    assert [(e.provenance, e.producer) for e in inferred] == [("inferred", "main.sales.orders")]


def test_a_declared_read_is_silent(tmp_path: Path) -> None:
    files = {"catalogs/main/sales/open.py": view('"SELECT * FROM main.sales.orders"', 'reads = "orders"')}
    assert codes(graph_of(tmp_path, files)) == {}


def test_a_short_name_is_qualified_in_the_consumer_scope(tmp_path: Path) -> None:
    graph = graph_of(tmp_path, {"catalogs/main/sales/open.py": view('"SELECT * FROM orders o"')})
    assert codes(graph) == {"sql_undeclared_read": "error"}


def test_tables_no_task_produces_are_ignored(tmp_path: Path) -> None:
    graph = graph_of(tmp_path, {"catalogs/main/sales/open.py": view('"SELECT * FROM ext.raw.events"')})
    assert codes(graph) == {}


def test_a_hard_coded_physical_name_warns(tmp_path: Path) -> None:
    context = ExecutionContext(environment="dev", catalogs={"main": "dev_main"})
    files = {"catalogs/main/sales/open.py": view('"SELECT * FROM dev_main.sales.orders"', 'reads = "orders"')}
    graph = graph_of(tmp_path, files, context)
    assert codes(graph) == {"sql_hardcoded_physical": "warning"}
    assert not graph.errors


def test_a_placeholder_adds_the_edge_and_binds_the_physical_name(tmp_path: Path) -> None:
    context = ExecutionContext(environment="dev", catalogs={"main": "dev_main"})
    files = {"catalogs/main/sales/open.py": view('"SELECT * FROM {{ref:orders}}"')}
    graph = graph_of(tmp_path, files, context)
    assert codes(graph) == {}
    assert graph.predecessors("main.sales.open") == ("main.sales.orders",)
    (edge,) = (e for e in graph.edges if e.consumer == "main.sales.open")
    assert (edge.reference, edge.target, edge.kind, edge.provenance) == (
        "orders",
        "main.sales.orders",
        "data",
        "inferred",
    )


def test_a_placeholder_may_name_a_task(tmp_path: Path) -> None:
    files = {"catalogs/main/sales/open.py": view('"SELECT * FROM {{ref:main.sales.orders}}"')}
    assert codes(graph_of(tmp_path, files)) == {}


def test_an_unknown_placeholder_is_an_error(tmp_path: Path) -> None:
    graph = graph_of(tmp_path, {"catalogs/main/sales/open.py": view('"SELECT * FROM {{ref:nothing}}"')})
    assert codes(graph) == {"sql_unknown_ref": "error"}


def test_metric_view_literal_sources_are_checked_and_outputs_are_not(tmp_path: Path) -> None:
    files = {
        "catalogs/main/sales/literal.py": """
            from bricksmith.tasks import MetricView

            class Literal(MetricView):
                source = "main.sales.orders"
                measures = {"n": "COUNT(1)"}
        """,
        "catalogs/main/sales/resolved.py": """
            from bricksmith.tasks import MetricView

            class Resolved(MetricView):
                source_output = "orders"
                measures = {"n": "COUNT(1)"}
        """,
    }
    context = ExecutionContext(environment="dev", catalogs={"main": "dev_main"})
    graph = graph_of(tmp_path, files, context)
    assert codes(graph, "main.sales.literal") == {"sql_undeclared_read": "error", "sql_hardcoded_physical": "warning"}
    assert codes(graph, "main.sales.resolved") == {}
