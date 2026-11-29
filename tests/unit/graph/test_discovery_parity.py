"""Discovery parity: the declaration read statically from each example task equals the imported class's."""

from __future__ import annotations

from pathlib import Path

import pytest

from bricksmith.runner.loader import load_task_class
from bricksmith.tasks.diagnostics import ERROR
from bricksmith.tasks.discovery import discover
from bricksmith.tasks.project import load_project

EXAMPLES = Path(__file__).resolve().parents[3] / "examples"
PROJECTS = ("shared_schema", "model_flow", "dedicated_scope")


@pytest.mark.parametrize("name", PROJECTS)
def test_every_example_task_declares_the_same_when_imported(name: str) -> None:
    root = EXAMPLES / name
    discovery = discover(load_project(root))
    assert discovery.definitions
    assert not [item for item in discovery.diagnostics if item.severity == ERROR]
    for definition in discovery.definitions:
        imported = load_task_class(root, definition.path, definition.cls).declaration
        assert definition.declaration == imported, f"{definition.path}:{definition.cls}"
