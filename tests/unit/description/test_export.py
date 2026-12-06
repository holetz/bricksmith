"""Exporting a bricksmith project as a neutral description: same graph, jobs, columns and durations."""

from __future__ import annotations

import textwrap
from pathlib import Path

import pytest

from bricksmith.description import load_description
from bricksmith.description.export import export_description, export_project
from bricksmith.errors import ValidationError
from bricksmith.graph import TaskGraph, load_graph

HEADER = "from bricksmith.tasks import OverwriteTable, Task\n"
TASKS = {
    "catalogs/main/shop/raw.py": """
        class Raw(Task):
            outputs = "raw_orders"
            external = "landing.feed.orders"
            def run(self, ctx): ...
    """,
    "catalogs/main/shop/orders.py": """
        class Orders(OverwriteTable):
            reads = "raw_orders"
            schema = {"id": "bigint", "amount": {"type": "double", "comment": "Order total"}}
            def build(self, ctx): ...
    """,
    "catalogs/main/shop/report.py": """
        class Report(Task):
            outputs = "report"
            reads = "orders"
            def run(self, ctx): ...
    """,
    "catalogs/main/shop/publish.py": """
        class Publish(Task):
            after = "report"
            def run(self, ctx): ...
    """,
}
JOBS = """
[jobs.nightly]
name = "Nightly orders"
select = ["main.shop.*"]
exclude = ["main.shop.publish"]

[jobs.publish]
select = ["main.shop.publish"]
"""
EXAMPLE = Path(__file__).resolve().parents[3] / "examples" / "shared_schema"


def project(root: Path, toml: str = JOBS) -> Path:
    for relative, text in TASKS.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(HEADER + textwrap.dedent(text), encoding="utf-8")
    (root / "bricksmith.toml").write_text(textwrap.dedent(toml), encoding="utf-8")
    return root


def same_graph(graph: TaskGraph, root_text: str) -> None:
    description = load_description(root_text)
    assert [task.id for task in description.tasks] == [node.id for node in graph.tasks]
    assert [(o.name, o.physical, o.producers) for o in description.outputs] == [
        (o.name, o.physical, o.producers) for o in graph.outputs
    ]
    assert {(e.consumer, e.producer, e.target, e.reference, e.kind, e.origin) for e in description.edges} == {
        (e.consumer, e.producer, e.target, e.reference, e.kind, e.provenance) for e in graph.edges
    }
    for task in description.tasks:
        node = graph.task(task.id)
        assert (task.name, task.kind, task.outputs, task.enabled, task.scope) == (
            node.name,
            node.kind,
            node.outputs,
            node.enabled,
            node.scope,
        )


def test_export_then_import_yields_the_same_graph(tmp_path: Path) -> None:
    root = project(tmp_path)
    graph = load_graph(root)
    assert graph.ok, graph.errors
    description = export_project(root)
    text = description.to_json()
    same_graph(graph, text)
    assert load_description(text) == description
    kinds = {e.kind for e in description.edges}
    assert {"data", "external", "after"} <= kinds


def test_jobs_follow_the_bundle_selection(tmp_path: Path) -> None:
    description = export_project(project(tmp_path))
    jobs = {job.key: (job.name, job.tasks) for job in description.jobs}
    assert jobs == {
        "nightly": ("Nightly orders", ("main.shop.orders", "main.shop.raw", "main.shop.report")),
        "publish": ("publish", ("main.shop.publish",)),
    }


def test_columns_come_from_the_declared_schema(tmp_path: Path) -> None:
    description = export_project(project(tmp_path, ""))
    outputs = {output.name: output for output in description.outputs}
    columns = [(c.name, c.type, c.comment) for c in outputs["main.shop.orders"].columns]
    assert columns == [("id", "bigint", ""), ("amount", "double", "Order total")]
    assert outputs["main.shop.report"].columns == ()
    assert description.jobs == ()


def test_durations_are_optional_and_checked(tmp_path: Path) -> None:
    graph = load_graph(project(tmp_path, ""))
    description = export_description(graph, durations={"main.shop.raw": 30})
    assert description.task("main.shop.raw").duration_seconds == pytest.approx(30.0)
    assert description.task("main.shop.report").duration_seconds is None
    with pytest.raises(ValidationError, match="unknown task"):
        export_description(graph, durations={"main.shop.ghost": 1})


def test_a_graph_with_errors_is_refused(tmp_path: Path) -> None:
    root = project(tmp_path, "")
    (root / "catalogs/main/shop/broken.py").write_text(
        HEADER + "class Broken(Task):\n    reads = 'nowhere'\n    def run(self, ctx): ...\n", encoding="utf-8"
    )
    with pytest.raises(ValidationError, match=r"error\(s\)"):
        export_project(root)


def test_the_example_project_round_trips() -> None:
    graph = load_graph(EXAMPLE)
    text = export_project(EXAMPLE).to_json()
    same_graph(graph, text)
    assert load_description(text).to_json() == text
