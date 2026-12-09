"""``--rate`` with ``[ops.budgets] max_run_cost``: the deployed run stops on the cost ceiling (synthetic project)."""

from __future__ import annotations

import json
import textwrap
from typing import TYPE_CHECKING

import pytest

from bricksmith.errors import EXIT_OK, EXIT_RUN_FAILED, EXIT_USAGE
from bricksmith.runner import InMemoryTableIO, run_entrypoint

if TYPE_CHECKING:
    from pathlib import Path

PROJECT = """
    from bricksmith.tasks import Task


    class Leaves(Task):
        outputs = "leaves"

        def run(self, ctx):
            ctx.write("leaves", [1])


    class Mulch(Task):
        outputs = "mulch"
        reads = ("main.garden.leaves",)

        def run(self, ctx):
            ctx.write("mulch", [2])
"""
BUDGETS = """
    [ops.budgets]
    max_run_cost = 0.5
"""


@pytest.fixture
def run_cost_ceiling_cli_root(tmp_path: Path) -> Path:
    path = tmp_path / "catalogs/main/garden/tasks.py"
    path.parent.mkdir(parents=True)
    path.write_text(textwrap.dedent(PROJECT), encoding="utf-8")
    (tmp_path / "bricksmith.toml").write_text(textwrap.dedent(BUDGETS), encoding="utf-8")
    return tmp_path


def apply(run_cost_ceiling_cli_root: Path, *extra: str) -> tuple[int, dict[str, tuple[str, str]]]:
    report = run_cost_ceiling_cli_root / "report.json"
    argv = ["--project", str(run_cost_ceiling_cli_root), "--no-input-check", "--report", str(report), *extra]
    code = run_entrypoint(argv, table_io=InMemoryTableIO())
    results = json.loads(report.read_text(encoding="utf-8"))["results"]
    return code, {r["task_id"]: (r["state"], r["reason"]) for r in results}


def test_a_rate_makes_the_declared_ceiling_stop_the_run(run_cost_ceiling_cli_root: Path) -> None:
    code, states = apply(run_cost_ceiling_cli_root, "--rate", "1e15")
    assert code == EXIT_RUN_FAILED
    assert set(states.values()) == {("not-run", "cost ceiling of 0.5 reached")}


def test_a_run_within_the_ceiling_succeeds(run_cost_ceiling_cli_root: Path) -> None:
    code, states = apply(run_cost_ceiling_cli_root, "--rate", "0.01")
    assert code == EXIT_OK
    assert {state for state, _ in states.values()} == {"succeeded"}


def test_a_ceiling_without_a_rate_is_reported_as_not_enforced(
    run_cost_ceiling_cli_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, states = apply(run_cost_ceiling_cli_root)
    assert code == EXIT_OK
    assert {state for state, _ in states.values()} == {"succeeded"}
    assert "max_run_cost 0.5 declared but not enforced: give --rate" in capsys.readouterr().err


def test_a_rate_must_be_positive(run_cost_ceiling_cli_root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code = run_entrypoint(
        ["--project", str(run_cost_ceiling_cli_root), "--no-input-check", "--rate", "0"], table_io=InMemoryTableIO()
    )
    assert code == EXIT_USAGE
    assert "--rate must be a positive cost per hour" in capsys.readouterr().err
