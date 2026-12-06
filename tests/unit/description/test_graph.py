"""A description rebuilds the same graph discovery finds, for what a description carries."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from bricksmith.description import load_description
from bricksmith.description.export import export_project
from bricksmith.description.graph import graph_from_description
from bricksmith.errors import ValidationError
from bricksmith.graph import load_graph
from tests.unit.description.test_export import project

if TYPE_CHECKING:
    from pathlib import Path


def test_the_rebuilt_graph_matches_discovery(tmp_path: Path) -> None:
    root = project(tmp_path)
    found = load_graph(root)
    rebuilt = graph_from_description(export_project(root))
    assert [(n.id, n.name, n.kind, n.outputs, n.enabled, n.scope, n.path, n.line, n.after) for n in rebuilt.tasks] == [
        (n.id, n.name, n.kind, n.outputs, n.enabled, n.scope, n.path, n.line, n.after) for n in found.tasks
    ]
    assert rebuilt.outputs == found.outputs
    assert {(e.consumer, e.producer, e.target, e.reference, e.kind, e.provenance) for e in rebuilt.edges} == {
        (e.consumer, e.producer, e.target, e.reference, e.kind, e.provenance) for e in found.edges
    }
    assert rebuilt.ok
    assert rebuilt.order() == found.order()


def test_the_source_path_and_line_round_trip(tmp_path: Path) -> None:
    description = export_project(project(tmp_path))
    task = description.task("main.shop.raw")
    assert task.path == "catalogs/main/shop/raw.py"
    assert task.line is not None
    assert load_description(description.to_json()) == description


def test_a_task_without_a_source_keeps_the_old_form() -> None:
    text = '{"format": "bricksmith.project-description", "version": 1, "tasks": [{"id": "a", "name": "a", "kind": "x", "outputs": []}], "outputs": [], "edges": []}'  # noqa: E501
    description = load_description(text)
    assert description.tasks[0].path is None
    assert "path" not in description.to_dict()["tasks"][0]  # type: ignore[index]
    assert graph_from_description(description).tasks[0].path == ""


@pytest.mark.parametrize(
    ("extra", "message"),
    [('"line": 0, "path": "a.py"', "line must be"), ('"line": 3', "line needs"), ('"path": ""', "path must be")],
)
def test_a_bad_source_is_refused(extra: str, message: str) -> None:
    text = (
        '{"format": "bricksmith.project-description", "version": 2, "tasks": [{"id": "a", "name": "a", "kind": "x", '
        f'"outputs": [], {extra}}}], "outputs": [], "edges": []}}'
    )
    with pytest.raises(ValidationError, match=message):
        load_description(text)


def test_source_keys_are_refused_in_a_version_1_document() -> None:
    text = (
        '{"format": "bricksmith.project-description", "version": 1, "tasks": [{"id": "a", "name": "a", "kind": "x", '
        '"outputs": [], "path": "a.py"}], "outputs": [], "edges": []}'
    )
    with pytest.raises(ValidationError, match="unknown key"):
        load_description(text)
