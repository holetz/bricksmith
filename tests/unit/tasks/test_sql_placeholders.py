"""``{{ref:...}}`` in SQL text is replaced with the physical name the plan bound for the run's target."""

from __future__ import annotations

import textwrap
from typing import TYPE_CHECKING

from bricksmith.context import ExecutionContext
from bricksmith.graph import load_graph
from bricksmith.plan import build_plan
from bricksmith.runner import InMemoryTableIO, apply_plan

if TYPE_CHECKING:
    from pathlib import Path

FILES = {
    "catalogs/main/sales/orders.py": """
        from bricksmith.tasks import Task

        class Orders(Task):
            def run(self, ctx):
                ctx.write("orders", ["row"])
    """,
    "catalogs/main/sales/open.py": """
        from bricksmith.tasks import View

        class Open(View):
            def build(self, ctx):
                return "SELECT * FROM {{ref:orders}} WHERE status = 'open'"
    """,
    "catalogs/main/sales/revenue.py": """
        from bricksmith.tasks import MetricView

        class Revenue(MetricView):
            source = "SELECT * FROM {{ref:orders}}"
            joins = ({"name": "o", "source": "{{ref:open}}", "on": "source.id = o.id"},)
            measures = {"n": "COUNT(1)"}
    """,
}


def _run(root: Path, catalogs: dict[str, str]) -> InMemoryTableIO:
    for relative, text in FILES.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(text), encoding="utf-8")
    context = ExecutionContext(environment="dev", catalogs=catalogs)
    graph = load_graph(root, context=context)
    assert not graph.errors, [item.text() for item in graph.errors]
    plan = build_plan(graph, roots=["main.sales.open", "main.sales.revenue"])
    io = InMemoryTableIO()
    apply_plan(plan, graph, project_root=root, execution=context, table_io=io)
    return io


def test_the_statement_names_the_physical_table_of_each_target(tmp_path: Path) -> None:
    dev = _run(tmp_path / "dev", {"main": "dev_main"})
    assert dev.tables["dev_main.sales.open"] == "SELECT * FROM dev_main.sales.orders WHERE status = 'open'"
    prod = _run(tmp_path / "prod", {})
    assert prod.tables["main.sales.open"] == "SELECT * FROM main.sales.orders WHERE status = 'open'"


def test_a_metric_view_resolves_placeholders_in_its_sources(tmp_path: Path) -> None:
    io = _run(tmp_path, {"main": "dev_main"})
    assert io.tables["dev_main.sales.revenue"] == {
        "source": "SELECT * FROM dev_main.sales.orders",
        "joins": {"o": "dev_main.sales.open"},
    }
