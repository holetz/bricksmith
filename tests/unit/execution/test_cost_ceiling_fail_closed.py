"""The cost ceiling bounds the whole invocation and fails closed on NaN (synthetic project)."""

from __future__ import annotations

import argparse
import textwrap
from typing import TYPE_CHECKING

import pytest

from bricksmith.cli.common import add_global_options
from bricksmith.errors import EXIT_OK, EXIT_RUN_FAILED, ValidationError
from bricksmith.graph import load_graph
from bricksmith.plan import build_plan
from bricksmith.runner import InMemoryTableIO
from bricksmith.runner.execute import check_cost_limits, cost_stop_reason
from bricksmith.runner.service import add_run_options, add_selection_options, apply_plans

if TYPE_CHECKING:
    from pathlib import Path

PROJECT = """
    import time

    from bricksmith.tasks import Task


    class Slow(Task):
        outputs = "slow"

        def run(self, ctx):
            time.sleep(0.3)
            ctx.write("slow", [1])
"""
NAN = float("nan")


def test_the_cost_clock_covers_every_plan_of_one_invocation(tmp_path: Path) -> None:
    path = tmp_path / "catalogs/main/shop/tasks.py"
    path.parent.mkdir(parents=True)
    path.write_text(textwrap.dedent(PROJECT), encoding="utf-8")
    (tmp_path / "bricksmith.toml").write_text("[ops.budgets]\nmax_run_cost = 0.5\n", encoding="utf-8")
    parser = argparse.ArgumentParser()
    add_global_options(parser, top=True)
    add_run_options(parser)
    add_selection_options(parser)
    args = parser.parse_args(["--project", str(tmp_path), "--no-input-check", "--rate", "3600"])
    graph = load_graph(tmp_path)
    # Cost equals elapsed seconds: each plan costs 0.3, so the third starts past 0.5 and must not run.
    assert apply_plans(args, (build_plan(graph),) * 3, graph, InMemoryTableIO()) == EXIT_RUN_FAILED


def test_one_plan_within_the_ceiling_still_succeeds(tmp_path: Path) -> None:
    path = tmp_path / "catalogs/main/shop/tasks.py"
    path.parent.mkdir(parents=True)
    path.write_text(textwrap.dedent(PROJECT), encoding="utf-8")
    (tmp_path / "bricksmith.toml").write_text("[ops.budgets]\nmax_run_cost = 0.5\n", encoding="utf-8")
    parser = argparse.ArgumentParser()
    add_global_options(parser, top=True)
    add_run_options(parser)
    add_selection_options(parser)
    args = parser.parse_args(["--project", str(tmp_path), "--no-input-check", "--rate", "3600"])
    graph = load_graph(tmp_path)
    assert apply_plans(args, (build_plan(graph),), graph, InMemoryTableIO()) == EXIT_OK


def test_a_nan_ceiling_is_refused() -> None:
    with pytest.raises(ValidationError, match="cost_ceiling must be positive"):
        check_cost_limits(NAN, lambda: 1.0)


def test_a_nan_ceiling_stops_the_run() -> None:
    reason = cost_stop_reason(NAN, lambda: 1e9, run_id="r", notifier=None)
    assert reason is not None
    assert reason.startswith("cost ceiling of ")


def test_a_nan_measure_stops_the_run() -> None:
    reason = cost_stop_reason(10.0, lambda: NAN, run_id="r", notifier=None)
    assert reason is not None
    assert reason.startswith("cost ceiling of ")


def test_a_measure_within_the_ceiling_does_not_stop_the_run() -> None:
    assert cost_stop_reason(10.0, lambda: 1.0, run_id="r", notifier=None) is None
