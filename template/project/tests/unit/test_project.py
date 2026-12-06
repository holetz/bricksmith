"""Offline checks of the starter: tasks are discovered, the registry validates, the repository is clean."""

import json
import subprocess
from pathlib import Path

import pytest

from bricksmith.cli.main import main

ROOT = Path(__file__).resolve().parents[2]


def test_tasks_are_discovered(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["tasks", "list", "--json", "--project", str(ROOT)]) == 0
    tasks = json.loads(capsys.readouterr().out)["tasks"]
    assert {task["name"] for task in tasks} == {"customer_spend", "customer_spend_band"}


def test_registry_is_valid(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["registry", "check", "--registry", str(ROOT / "registry" / "columns.toml")]) == 0
    capsys.readouterr()


def test_repository_hygiene(capsys: pytest.CaptureFixture[str]) -> None:
    command = ["git", "rev-parse", "--show-toplevel"]
    inside = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, check=False)
    if inside.returncode != 0 or Path(inside.stdout.strip()).resolve() != ROOT:
        pytest.skip("not yet a git repository of its own; run git init and commit to enable the hygiene check")
    code = main(["hygiene", "check", "--project", str(ROOT)])
    assert code == 0, capsys.readouterr().out
