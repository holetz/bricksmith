"""The deploy target selects physical names in the graph, the bundle resources and the ``tasks`` commands."""

from __future__ import annotations

import json
import textwrap
from typing import TYPE_CHECKING

from bricksmith.cli.main import main
from bricksmith.context import resolve_context
from bricksmith.dab import build_resources
from bricksmith.graph import TaskGraph, load_graph

if TYPE_CHECKING:
    from pathlib import Path

    import pytest

TASKS = {
    "catalogs/core/sales/orders.py": """
        from bricksmith.tasks import Task

        class Orders(Task):
            def run(self, ctx): ...
    """,
    "catalogs/core/sales/totals.py": """
        from bricksmith.tasks import Task

        class Totals(Task):
            reads = "orders"
            def run(self, ctx): ...
    """,
}

TOML = """
[bundle]
wheel = "dist/bricksmith-0.0.0-py3-none-any.whl"

[mappings.schemas]
sales = "sales_main"

[targets.dev]
catalog_prefix = "dev_{user}_"
read_fallback = ["prod"]

[targets.qa.mappings.catalogs]
core = "core_qa"

[targets.prod]
"""


def project(root: Path) -> Path:
    for relative, text in TASKS.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(text), encoding="utf-8")
    (root / "bricksmith.toml").write_text(TOML, encoding="utf-8")
    return root


def physical(graph: TaskGraph) -> dict[str, str]:
    return {output.name: output.physical for output in graph.outputs}


def test_targets_change_physical_names_but_never_task_ids(tmp_path: Path) -> None:
    root = project(tmp_path)
    base = load_graph(root)
    dev = load_graph(root, context=resolve_context(target="dev", environ={"BRICKSMITH_USER": "ana"}))
    qa = load_graph(root, target="qa")
    assert base.ok, base.errors
    assert [t.id for t in base.tasks] == [t.id for t in dev.tasks] == [t.id for t in qa.tasks]
    assert physical(base)["core.sales.orders"] == "core.sales_main.orders"
    assert physical(dev)["core.sales.orders"] == "dev_ana_core.sales_main.orders"
    assert physical(qa)["core.sales.orders"] == "core_qa.sales_main.orders"


def test_explicit_target_argument_wins_over_the_context(tmp_path: Path) -> None:
    root = project(tmp_path)
    graph = load_graph(root, context=resolve_context(target="dev", environ={}), target="qa")
    assert physical(graph)["core.sales.totals"] == "core_qa.sales_main.totals"
    assert graph.read_levels == ()


def test_read_levels_list_the_target_then_its_fallback(tmp_path: Path) -> None:
    root = project(tmp_path)
    graph = load_graph(root, context=resolve_context(target="dev", environ={"BRICKSMITH_USER": "ana"}))
    assert [(level.name, level.physical["core.sales.orders"]) for level in graph.read_levels] == [
        ("dev", "dev_ana_core.sales_main.orders"),
        ("prod", "core.sales_main.orders"),
    ]
    again = TaskGraph.from_json(graph.to_json())
    assert again.read_levels == graph.read_levels


def test_graph_json_has_no_read_levels_without_a_fallback(tmp_path: Path) -> None:
    graph = load_graph(project(tmp_path))
    assert "read_levels" not in graph.to_dict()


def test_bundle_resources_use_the_target_names(tmp_path: Path) -> None:
    root = project(tmp_path)
    assert [s.catalog for s in build_resources(root).resources.schemas] == ["core"]
    qa = build_resources(root, target="qa").resources
    assert [(s.catalog, s.name) for s in qa.schemas] == [("core_qa", "sales_main")]


def test_tasks_commands_follow_an_explicit_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = project(tmp_path)
    monkeypatch.setenv("BRICKSMITH_USER", "Ana")
    assert main(["tasks", "graph", "--project", str(root), "--target", "dev", "--json"]) == 0
    shown = json.loads(capsys.readouterr().out)
    assert {o["name"]: o["physical"] for o in shown["outputs"]}["core.sales.orders"] == "dev_ana_core.sales_main.orders"
    assert main(["tasks", "graph", "--project", str(root), "--json"]) == 0
    plain = json.loads(capsys.readouterr().out)
    assert {o["name"]: o["physical"] for o in plain["outputs"]}["core.sales.orders"] == "core.sales_main.orders"
