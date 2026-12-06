"""Offline checks of the starter: the tasks are discovered and the registry validates."""

import json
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
