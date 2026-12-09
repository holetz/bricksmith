"""bricksmith run startup: the worker startup report from the project's run log; writes nothing."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest

from bricksmith.cli.main import main
from bricksmith.errors import EXIT_OK, EXIT_USAGE
from bricksmith.ops.events import WORKER_STARTED, Event
from bricksmith.ops.runlog import DEFAULT_PATH
from bricksmith.runner.startup import WorkerStartup

if TYPE_CHECKING:
    from pathlib import Path


def event(run_id: str, name: str, worker_class: str, ready: float, claim: float) -> str:
    record = WorkerStartup(name, worker_class, 0.0, ready, ready + 30, claim)
    return Event(WORKER_STARTED, run_id, "fp", fields=record.to_dict()).to_json_line()


@pytest.fixture
def run_startup_cli_project(tmp_path: Path) -> Path:
    store = tmp_path / DEFAULT_PATH
    store.parent.mkdir(parents=True)
    lines = [event("r1", "a", "default", 10, 50), event("r1", "b", "default", 20, 70), event("r2", "c", "big", 90, 150)]
    store.write_text("\n".join(["garbage", *lines]) + "\n", encoding="utf-8")
    return tmp_path


def test_the_report_covers_every_run_in_json(run_startup_cli_project: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["run", "startup", "--project", str(run_startup_cli_project), "--json"]) == EXIT_OK
    payload = json.loads(capsys.readouterr().out)
    big, default = payload["classes"]
    assert (big["worker_class"], big["workers"], default["workers"]) == ("big", 1, 2)
    assert default["phases"]["submit_to_ready"] == {"samples": 2, "median": 15.0, "p90": 20.0}
    assert default["phases"]["total"]["median"] == 60.0
    assert payload["skipped"] == 1


def test_one_run_and_text_output(run_startup_cli_project: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["run", "startup", "--project", str(run_startup_cli_project), "--run", "r2"]) == EXIT_OK
    out = capsys.readouterr().out
    assert "class    big  workers 1" in out
    assert "default" not in out


def test_an_explicit_log_path_is_read(
    run_startup_cli_project: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    moved = tmp_path / "elsewhere.jsonl"
    (run_startup_cli_project / DEFAULT_PATH).rename(moved)
    assert main(["run", "startup", "--log", str(moved), "--json"]) == EXIT_OK
    assert len(json.loads(capsys.readouterr().out)["classes"]) == 2


def test_an_unknown_run_is_an_empty_report(run_startup_cli_project: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["run", "startup", "--project", str(run_startup_cli_project), "--run", "missing"]) == EXIT_OK
    assert "no worker startup recorded" in capsys.readouterr().out


def test_a_missing_log_is_a_usage_error(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["run", "startup", "--project", str(tmp_path)]) == EXIT_USAGE
    assert "no run log at" in capsys.readouterr().err
