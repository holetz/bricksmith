"""``bricksmith tasks affected`` and ``tasks list --affected`` print the selection of a diff."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest

from bricksmith.cli.main import main
from tests.unit.affected.test_select import FILES, PROJECT, git, touch, write

if TYPE_CHECKING:
    from pathlib import Path


@pytest.fixture
def cli_project(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q")
    write(root, "bricksmith.toml", PROJECT)
    for relative, text in FILES.items():
        write(root, relative, text)
    git(root, "add", "-A")
    git(root, "-c", "core.hooksPath=/dev/null", "commit", "-q", "-m", "base")
    return root


def run(capsys: pytest.CaptureFixture[str], *args: str) -> tuple[int, str, str]:
    code = main(list(args))
    out, err = capsys.readouterr()
    return code, out, err


def test_the_json_report_carries_every_selection(cli_project: Path, capsys: pytest.CaptureFixture[str]) -> None:
    touch(cli_project, "catalogs/main/side/other.py")
    code, out, _ = run(capsys, "tasks", "affected", "--project", str(cli_project), "--base", "HEAD", "--json")
    assert code == 0
    payload = json.loads(out)
    assert sorted(payload) == [
        "base",
        "changed",
        "dashboards",
        "docs",
        "everything",
        "findings",
        "genie_spaces",
        "merge_base",
        "outside",
        "reasons",
        "tasks",
        "tests",
    ]
    assert payload["tasks"] == ["main.side.other"]
    assert payload["genie_spaces"] == ["side"]
    assert payload["tests"] == ["tests/test_side.py"]
    assert payload["everything"] is False


def test_the_text_report_lists_each_kind(cli_project: Path, capsys: pytest.CaptureFixture[str]) -> None:
    touch(cli_project, "catalogs/main/side/other.py")
    code, out, _ = run(capsys, "tasks", "affected", "--project", str(cli_project), "--base", "HEAD")
    assert code == 0
    assert "tasks (1):\n  main.side.other" in out
    assert "dashboards (1):\n  boards/overview.py:SIDE" in out


def test_only_prints_one_path_per_line(cli_project: Path, capsys: pytest.CaptureFixture[str]) -> None:
    touch(cli_project, "lib/cleaning.py")
    code, out, _ = run(capsys, "tasks", "affected", "--project", str(cli_project), "--base", "HEAD", "--only", "tests")
    assert code == 0
    assert out.splitlines() == ["tests/test_cleaning.py", "tests/test_summary.py"]


def test_only_tests_prints_the_test_roots_on_fallback(cli_project: Path, capsys: pytest.CaptureFixture[str]) -> None:
    write(cli_project, "mystery.bin", "?")
    args = ["tasks", "affected", "--project", str(cli_project), "--base", "HEAD", "--only", "tests"]
    assert run(capsys, *args)[1].splitlines() == ["tests"]
    code, out, _ = run(capsys, *args, "--tests", "tests/data", "--json")
    assert code == 0
    assert json.loads(out) == {"everything": True, "tests": ["tests/data"]}


def test_only_prints_nothing_when_nothing_is_selected(cli_project: Path, capsys: pytest.CaptureFixture[str]) -> None:
    touch(cli_project, "notes/todo.txt")
    code, out, _ = run(capsys, "tasks", "affected", "--project", str(cli_project), "--base", "HEAD", "--only", "tests")
    assert code == 0
    assert out.strip() == ""


def test_list_affected_filters_the_task_list(cli_project: Path, capsys: pytest.CaptureFixture[str]) -> None:
    touch(cli_project, "lib/cleaning.py")
    code, out, _ = run(capsys, "tasks", "list", "--project", str(cli_project), "--affected", "--base", "HEAD", "--json")
    assert code == 0
    assert [task["id"] for task in json.loads(out)["tasks"]] == ["main.shop.clean", "main.shop.summary"]
    code, out, _ = run(capsys, "tasks", "list", "--project", str(cli_project), "--json")
    assert len(json.loads(out)["tasks"]) == 4


def test_list_needs_base_with_affected_and_affected_with_base(
    cli_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, _, err = run(capsys, "tasks", "list", "--project", str(cli_project), "--affected")
    assert code == 2
    assert "--affected needs --base" in err
    code, _, err = run(capsys, "tasks", "list", "--project", str(cli_project), "--base", "HEAD")
    assert code == 2
    assert "only read with --affected" in err


def test_a_bad_ref_exits_4(cli_project: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code, _, err = run(capsys, "tasks", "affected", "--project", str(cli_project), "--base", "no-such-ref")
    assert code == 4
    assert "git rev-parse failed" in err
