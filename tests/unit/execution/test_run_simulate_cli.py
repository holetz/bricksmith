"""bricksmith run simulate: replays a recorded run from the project's run log against a saved plan; executes nothing."""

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
def run_simulate_cli_project(tmp_path: Path) -> Path:
    """A project whose run log holds an older run and run ``now`` of GRAPH, and whose plan file is saved."""
    old = history(GRAPH, {"a": 100, "b": 50, "c": 60, "d": 30})
    now = (
        Recorder("now", GRAPH.fingerprint).started()
        .task("a", 20, 120, worker="w1").task("b", 35, 85, worker="w2")
        .task("d", 85, 115, worker="w2").task("c", 121, 182, worker="w1")
        .finished(184)
    )  # fmt: skip
    store = tmp_path / DEFAULT_PATH
    store.parent.mkdir(parents=True)
    store.write_text("\n".join(old.lines + now.lines) + "\n", encoding="utf-8")
    (tmp_path / "plan.json").write_text(GRAPH.to_json(), encoding="utf-8")
    return tmp_path


def run(run_simulate_cli_project: Path, *extra: str) -> list[str]:
    return [
        "run",
        "simulate",
        "--project",
        str(run_simulate_cli_project),
        "--plan",
        str(run_simulate_cli_project / "plan.json"),
        *extra,
    ]


def test_the_most_recent_run_is_replayed_within_tolerance(
    run_simulate_cli_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main([*run(run_simulate_cli_project), "--json"]) == EXIT_OK
    payload = json.loads(capsys.readouterr().out)
    assert payload["run_id"] == "now"
    assert payload["within_tolerance"] is True
    assert payload["recorded_wall_seconds"] == 184.0
    assert [c["workers"] for c in payload["classes"]] == [2]


def test_text_output_names_the_wall_the_deviation_and_each_class(
    run_simulate_cli_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(run(run_simulate_cli_project, "--run", "now", "--rate", "2.5")) == EXIT_OK
    out = capsys.readouterr().out
    assert "simulated wall 181s" in out
    assert "within the tolerance" in out
    assert "class    default  workers 2" in out
    assert "cost" in out


def test_workers_startup_rate_and_weight_change_the_replay(
    run_simulate_cli_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    extra = ("--workers", "default=1", "--startup", "0", "--rate", "default=4", "--max-weight", "2", "--json")
    assert main(run(run_simulate_cli_project, *extra)) == EXIT_OK
    payload = json.loads(capsys.readouterr().out)
    assert payload["wall_seconds"] == 241.0
    (usage,) = payload["classes"]
    assert (usage["workers"], usage["rate"], usage["startup_hours"]) == (1, 4.0, 0.0)
    assert usage["cost"] == pytest.approx(4.0 * 241 / 3600)


def test_an_explicit_log_path_is_read(
    run_simulate_cli_project: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    moved = tmp_path / "elsewhere.jsonl"
    (run_simulate_cli_project / DEFAULT_PATH).rename(moved)
    assert main([*run(run_simulate_cli_project, "--log", str(moved)), "--json"]) == EXIT_OK
    assert json.loads(capsys.readouterr().out)["run_id"] == "now"


@pytest.mark.parametrize(
    ("extra", "message"),
    [
        (("--run", "missing"), "no run missing"),
        (("--workers", "default=many"), "--workers expects"),
        (("--rate", "x"), "--rate expects"),
        (("--elastic",), "--elastic needs --ceiling"),
        (("--ceiling", "5"), "apply only with --elastic"),
        (("--max-workers", "2"), "apply only with --elastic"),
        (("--elastic", "--ceiling", "5", "--max-workers", "x"), "--max-workers expects"),
    ],
)
def test_usage_errors(
    run_simulate_cli_project: Path, capsys: pytest.CaptureFixture[str], extra: tuple[str, ...], message: str
) -> None:
    assert main(run(run_simulate_cli_project, *extra)) == EXIT_USAGE
    assert message in capsys.readouterr().err


def test_an_empty_log_is_a_usage_error(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "plan.json").write_text(GRAPH.to_json(), encoding="utf-8")
    assert main(run(tmp_path)) == EXIT_USAGE
    assert "no run recorded" in capsys.readouterr().err


def test_elastic_replays_against_the_fixed_pool(
    run_simulate_cli_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    extra = ("--elastic", "--ceiling", "10", "--rate", "2", "--max-workers", "2", "--startup", "5", "--json")
    assert main(run(run_simulate_cli_project, *extra)) == EXIT_OK
    payload = json.loads(capsys.readouterr().out)
    fixed, grown = payload["fixed"], payload["elastic"]
    assert fixed["elastic"] is False
    assert grown["elastic"] is True
    assert [c["workers"] for c in fixed["classes"]] == [2]
    assert grown["peak_cost_per_hour"] <= 10.0
    assert {t["outcome"] for t in grown["tasks"]} == {"succeeded"}


def test_elastic_text_names_the_differences_and_the_ceiling(
    run_simulate_cli_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(run(run_simulate_cli_project, "--elastic", "--ceiling", "3", "--rate", "1")) == EXIT_OK
    out = capsys.readouterr().out
    assert "class    default  workers 2" in out
    assert "elastic  wall" in out
    assert "of ceiling 3.00/h" in out
    assert "elastic  default  workers" in out


def test_a_ceiling_too_low_for_any_worker_is_refused(
    run_simulate_cli_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(run(run_simulate_cli_project, "--elastic", "--ceiling", "1", "--rate", "2")) != EXIT_OK
    assert "ceiling admits no worker" in capsys.readouterr().err
