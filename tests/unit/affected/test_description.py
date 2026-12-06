"""Affected selection from a description alone matches discovery on the same project."""

from __future__ import annotations

import json
import sys
from typing import TYPE_CHECKING

import pytest

from bricksmith.affected import select_affected
from bricksmith.cli.main import main
from bricksmith.description import load_description
from bricksmith.description.export import export_project
from tests.unit.affected.test_select import FILES, PROJECT, git, selected, touch, write

if TYPE_CHECKING:
    from pathlib import Path

CHANGES = ("lib/cleaning.py", "catalogs/main/side/other.py", "catalogs/main/shop/summary.py", "docs/plain.md")


def commit_repo(root: Path, files: dict[str, str]) -> Path:
    root.mkdir()
    git(root, "init", "-q")
    write(root, "bricksmith.toml", PROJECT)
    for relative, text in files.items():
        write(root, relative, text)
    git(root, "add", "-A")
    git(root, "-c", "core.hooksPath=/dev/null", "commit", "-q", "-m", "base")
    return root


@pytest.fixture
def discovered(tmp_path: Path) -> Path:
    return commit_repo(tmp_path / "discovered", FILES)


@pytest.fixture
def engine(tmp_path: Path) -> Path:
    """The same project with no task class anywhere: another engine's modules, only a description names the tasks."""
    plain = {k: ("# another engine's task\n" if k.startswith("catalogs/") else v) for k, v in FILES.items()}
    plain["catalogs/main/shop/clean.py"] = "from lib.cleaning import tidy  # another engine's task\n"
    return commit_repo(tmp_path / "engine", plain)


@pytest.fixture
def description_file(discovered: Path, tmp_path: Path) -> Path:
    path = tmp_path / "project.json"
    path.write_text(export_project(discovered).to_json(), encoding="utf-8")
    return path


@pytest.mark.parametrize("changed", CHANGES)
def test_a_description_selects_what_discovery_selects(
    discovered: Path, engine: Path, description_file: Path, changed: str
) -> None:
    touch(discovered, changed)
    touch(engine, changed)
    expected = select_affected(discovered, "HEAD")
    described = select_affected(engine, "HEAD", description=load_description(description_file))
    assert selected(described) == selected(expected)
    assert described.everything == expected.everything
    assert described.tasks or changed == "docs/plain.md"


def test_the_cli_reads_the_description_instead_of_discovery(
    engine: Path, description_file: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, "dont_write_bytecode", True)  # a second run must not see the first one's .pyc files
    touch(engine, "catalogs/main/side/other.py")
    base = ["--project", str(engine), "--base", "HEAD", "--description", str(description_file)]
    assert main(["tasks", "affected", *base, "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["tasks"] == ["main.side.other"]
    assert main(["tasks", "list", "--affected", *base, "--json"]) == 0
    assert [task["id"] for task in json.loads(capsys.readouterr().out)["tasks"]] == ["main.side.other"]
    assert main(["tasks", "list", "--project", str(engine)]) == 0
    assert "no tasks found" in capsys.readouterr().out


def test_a_task_without_a_path_is_reported(engine: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    text = (
        '{"format": "bricksmith.project-description", "version": 1, "outputs": [], "edges": [], '
        '"tasks": [{"id": "x.y.z", "name": "z", "kind": "job", "outputs": []}]}'
    )
    path = tmp_path / "nopath.json"
    path.write_text(text, encoding="utf-8")
    touch(engine, "lib/cleaning.py")
    assert (
        main(["tasks", "affected", "--project", str(engine), "--base", "HEAD", "--description", str(path), "--json"])
        == 0
    )
    payload = json.loads(capsys.readouterr().out)
    assert payload["tasks"] == []
    assert any("x.y.z" in finding for finding in payload["findings"])
