"""Hygiene rules over synthetic git repositories: one fixture per violation, and a clean one."""

from __future__ import annotations

import json
import subprocess
from typing import TYPE_CHECKING

import pytest

from bricksmith.errors import ConfigError
from bricksmith.hygiene import HygieneConfig, check_repository, load_config, parse_config

if TYPE_CHECKING:
    from pathlib import Path

FOLDERS = ("src", "tests")


def _git(root: Path, *args: str) -> None:
    command = ["git", "-c", "user.name=test", "-c", "user.email=test@example.com", *args]
    subprocess.run(command, cwd=root, check=True, capture_output=True)


def _repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q")
    (root / "src").mkdir()
    (root / "src" / "orders.py").write_text("ORDERS = 1\n", encoding="utf-8")
    (root / "tests").mkdir()
    (root / "tests" / "test_orders.py").write_text("def test_it() -> None:\n    pass\n", encoding="utf-8")
    (root / "README.md").write_text("# demo\n", encoding="utf-8")
    (root / ".gitignore").write_text("*.log\n", encoding="utf-8")
    return root


def _commit(root: Path, *extra: str) -> None:
    _git(root, "add", "-A")
    if extra:
        _git(root, "add", "-f", *extra)
    _git(root, "commit", "-qm", "fixture")


def _notebook(outputs: list[object]) -> str:
    cell = {"cell_type": "code", "execution_count": None, "metadata": {}, "outputs": outputs, "source": ["1 + 1"]}
    return json.dumps({"cells": [cell], "metadata": {}, "nbformat": 4, "nbformat_minor": 5})


def _rules(root: Path, config: HygieneConfig | None = None) -> list[tuple[str, str]]:
    report = check_repository(root, config or HygieneConfig(folders=FOLDERS))
    return [(finding.rule, finding.path) for finding in report.findings]


def test_clean_repository_passes(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    (root / "src" / "clean.ipynb").write_text(_notebook([]), encoding="utf-8")
    _commit(root)
    report = check_repository(root, HygieneConfig(folders=FOLDERS))
    assert report.ok
    assert report.files == 5


def test_file_over_the_cap_fails(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    (root / "src" / "blob.bin").write_bytes(b"x" * 2048)
    _commit(root)
    assert _rules(root, HygieneConfig(max_file_bytes=1024, folders=FOLDERS)) == [("file_too_large", "src/blob.bin")]


def test_notebook_with_saved_outputs_fails(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    output = {"output_type": "stream", "name": "stdout", "text": ["2\n"]}
    (root / "src" / "explore.ipynb").write_text(_notebook([output]), encoding="utf-8")
    _commit(root)
    assert _rules(root) == [("notebook_outputs", "src/explore.ipynb")]


def test_unreadable_notebook_fails(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    (root / "src" / "broken.ipynb").write_text("{not json", encoding="utf-8")
    _commit(root)
    assert _rules(root) == [("notebook_unreadable", "src/broken.ipynb")]


@pytest.mark.parametrize("body", ['{"cells": null}', '{"cells": 3}', '{"cells": {"a": 1}}', "[]"])
def test_notebook_with_malformed_cells_is_unreadable_and_the_check_goes_on(tmp_path: Path, body: str) -> None:
    root = _repo(tmp_path)
    (root / "src" / "broken.ipynb").write_text(body, encoding="utf-8")
    (root / "src" / "explore.ipynb").write_text(_notebook([{"output_type": "stream"}]), encoding="utf-8")
    _commit(root)
    assert sorted(_rules(root)) == [
        ("notebook_outputs", "src/explore.ipynb"),
        ("notebook_unreadable", "src/broken.ipynb"),
    ]


@pytest.mark.parametrize("name", ["order report.py", "relatório.py"])
def test_path_with_space_or_non_ascii_fails(tmp_path: Path, name: str) -> None:
    root = _repo(tmp_path)
    (root / "src" / name).write_text("X = 1\n", encoding="utf-8")
    _commit(root)
    assert _rules(root) == [("path_characters", f"src/{name}")]


def test_force_added_ignored_file_fails(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    (root / "src" / "run.log").write_text("noise\n", encoding="utf-8")
    _commit(root, "src/run.log")
    assert _rules(root) == [("ignored_tracked", "src/run.log")]


def test_undeclared_top_level_folder_fails(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    (root / "scratch").mkdir()
    (root / "scratch" / "notes.md").write_text("draft\n", encoding="utf-8")
    _commit(root)
    assert _rules(root) == [("undeclared_folder", "scratch")]


def test_untracked_files_are_not_checked(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    _commit(root)
    (root / "scratch").mkdir()
    (root / "scratch" / "big file.bin").write_bytes(b"x" * 4096)
    assert _rules(root, HygieneConfig(max_file_bytes=1024, folders=FOLDERS)) == []


def test_not_a_git_work_tree_is_a_config_error(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="not a git work tree"):
        check_repository(tmp_path, HygieneConfig())


def test_a_subfolder_of_a_work_tree_is_a_config_error(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    _commit(root)
    with pytest.raises(ConfigError, match="not the root of a git work tree"):
        check_repository(root / "src", HygieneConfig())


def test_config_is_read_from_the_project_file(tmp_path: Path) -> None:
    (tmp_path / "bricksmith.toml").write_text('[hygiene]\nmax_file_bytes = 10\nfolders = ["src"]\n', encoding="utf-8")
    assert load_config(tmp_path) == HygieneConfig(max_file_bytes=10, folders=("src",))
    assert load_config(tmp_path / "missing") == HygieneConfig()


@pytest.mark.parametrize(
    "table",
    [{"max_file_bytes": 0}, {"max_file_bytes": True}, {"folders": "src"}, {"folders": [""]}, {"cap": 1}, []],
)
def test_invalid_config_is_refused(table: object) -> None:
    with pytest.raises(ConfigError):
        parse_config(table)
