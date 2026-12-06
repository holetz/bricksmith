"""The catalog renders from a description alone, with the tables, lineage and sources discovery gives."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from bricksmith.cli.main import main
from bricksmith.description.export import export_project
from tests.unit.catalogdocs.test_catalog import project

if TYPE_CHECKING:
    from pathlib import Path

    import pytest

BASE = ("--env", "free")
KEYS = ("tables", "lineage")


def test_a_description_renders_the_same_tables_and_lineage(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = project(tmp_path / "discovered")
    described = tmp_path / "project.json"
    described.write_text(export_project(root).to_json(), encoding="utf-8")
    empty = tmp_path / "other-engine"
    empty.mkdir()  # no bricksmith.toml and no task module: only the description names the tasks

    assert main([*BASE, "catalog", "render", "--format", "json", "--project", str(root)]) == 0
    found = json.loads(capsys.readouterr().out)
    assert (
        main([*BASE, "catalog", "render", "--format", "json", "--project", str(empty), "--description", str(described)])
        == 0
    )
    rebuilt = json.loads(capsys.readouterr().out)

    for key in KEYS:
        assert rebuilt[key] == found[key]
    assert next(table["name"] for table in rebuilt["tables"]) == "main.sales.churn_runs"


def test_a_pathless_task_lists_no_source(tmp_path: Path) -> None:
    described = tmp_path / "project.json"
    described.write_text(
        '{"format": "bricksmith.project-description", "version": 1, "edges": [], '
        '"tasks": [{"id": "a.b.t", "name": "t", "kind": "job", "outputs": ["a.b.out"]}], '
        '"outputs": [{"name": "a.b.out", "physical": "a.b.out", "producers": ["a.b.t"]}]}',
        encoding="utf-8",
    )
    pages = tmp_path / "pages"
    assert main([*BASE, "catalog", "render", "--description", str(described), "--pages", str(pages)]) == 0
    page = (pages / "tables" / "a.b.out.md").read_text(encoding="utf-8")
    assert "a.b.out" in page
    assert "#L" not in page
