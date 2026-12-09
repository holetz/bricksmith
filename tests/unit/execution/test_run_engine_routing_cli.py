"""bricksmith run engine-routing: the proposal from two recorded slice runs; it previews and edits no task."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest

from bricksmith.cli.main import main
from bricksmith.errors import EXIT_OK, EXIT_USAGE
from bricksmith.ops.runlog import DEFAULT_PATH
from tests.unit.execution.test_simulate import GRAPH, Recorder, history

if TYPE_CHECKING:
    from pathlib import Path


@pytest.fixture
def run_engine_routing_cli_project(tmp_path: Path) -> Path:
    """A run log with an older run, a slice run per class and the run ``now`` of GRAPH, and its saved plan."""
    old = history(GRAPH, {"a": 100, "b": 50, "c": 60, "d": 30})
    std = Recorder("std", "other").started().task("a", 0, 100).task("b", 0, 50).task("d", 0, 30).finished(100)
    acc = Recorder("acc", "other").started().task("a", 0, 20).task("b", 0, 45).task("d", 0, 3).finished(45)
    now = (
        Recorder("now", GRAPH.fingerprint).started()
        .task("a", 20, 120, worker="w1").task("b", 35, 85, worker="w2")
        .task("d", 85, 115, worker="w2").task("c", 121, 182, worker="w1")
        .finished(184)
    )  # fmt: skip
    store = tmp_path / DEFAULT_PATH
    store.parent.mkdir(parents=True)
    store.write_text("\n".join(old.lines + std.lines + acc.lines + now.lines) + "\n", encoding="utf-8")
    (tmp_path / "plan.json").write_text(GRAPH.to_json(), encoding="utf-8")
    return tmp_path


def run(run_engine_routing_cli_project: Path, *extra: str) -> list[str]:
    return [
        "run",
        "engine-routing",
        "--project",
        str(run_engine_routing_cli_project),
        "--standard-run",
        "std",
        "--accelerated-run",
        "acc",
        "--factor",
        "2",
        "--rate",
        "3.6",
        *extra,
    ]


def test_the_table_names_both_durations_both_costs_and_the_decision_and_writes_nothing(
    run_engine_routing_cli_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(run(run_engine_routing_cli_project)) == EXIT_OK
    out = capsys.readouterr().out
    assert "a  100  20  0.1000  0.0400  route (gain)" in out
    assert "b  50  45  0.0500  0.0900  keep (no gain)" in out
    assert 'a  ops = {"worker_class": "accelerated"}' in out
    assert "preview only" in out
    assert not list(run_engine_routing_cli_project.glob("*.routing.json"))


def test_json_carries_the_proposal(run_engine_routing_cli_project: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main([*run(run_engine_routing_cli_project), "--json"]) == EXIT_OK
    payload = json.loads(capsys.readouterr().out)
    assert payload["proposal"]["routed"] == ["a", "d"]
    assert payload["left_out"] == {}


def test_out_writes_only_the_proposal_file_and_never_overwrites_it(
    run_engine_routing_cli_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    target = run_engine_routing_cli_project / "proposal.json"
    assert main(run(run_engine_routing_cli_project, "--out", str(target))) == EXIT_OK
    assert json.loads(target.read_text(encoding="utf-8"))["routed"] == ["a", "d"]
    assert (run_engine_routing_cli_project / "plan.json").read_text(encoding="utf-8") == GRAPH.to_json()
    capsys.readouterr()
    assert main(run(run_engine_routing_cli_project, "--out", str(target))) == EXIT_USAGE
    assert "never overwritten" in capsys.readouterr().err


def test_ceiling_replays_a_run_with_and_without_the_routing(
    run_engine_routing_cli_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    plan = str(run_engine_routing_cli_project / "plan.json")
    assert (
        main([*run(run_engine_routing_cli_project, "--ceiling", "50", "--run", "now", "--plan", plan), "--json"])
        == EXIT_OK
    )
    payload = json.loads(capsys.readouterr().out)
    assert payload["simulator"]["no_more_costly"] is True
    assert main(run(run_engine_routing_cli_project, "--ceiling", "50", "--run", "now", "--plan", plan)) == EXIT_OK
    assert "simulator  without" in capsys.readouterr().out


def test_ceiling_without_a_run_and_a_plan_is_a_usage_error(run_engine_routing_cli_project: Path) -> None:
    assert main(run(run_engine_routing_cli_project, "--ceiling", "50")) == EXIT_USAGE
