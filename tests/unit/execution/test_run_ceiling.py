"""A run's ceiling: once it has passed no task starts and the pending ones end not-run (synthetic project)."""

from __future__ import annotations

import textwrap
from typing import TYPE_CHECKING

import pytest

from bricksmith.context import ExecutionContext
from bricksmith.errors import ValidationError
from bricksmith.graph import load_graph
from bricksmith.plan import build_plan
from bricksmith.runner import InMemoryTableIO, run_plan

if TYPE_CHECKING:
    from pathlib import Path

    from bricksmith.runner.report import RunReport

CTX = ExecutionContext(environment="test", parameters={})
PROJECT = """
    from bricksmith.tasks import Task


    class First(Task):
        outputs = "first"

        def run(self, ctx):
            ctx.write("first", [1])


    class Second(Task):
        outputs = "second"
        reads = ("main.sales.first",)

        def run(self, ctx):
            ctx.write("second", [2])
"""


class Clock:
    """A clock that moves ``step`` seconds each time it is read."""

    def __init__(self, step: float) -> None:
        self.now, self.step = 0.0, step

    def __call__(self) -> float:
        self.now += self.step
        return self.now


def run(tmp_path: Path, **options: object) -> RunReport:
    path = tmp_path / "catalogs/main/sales/tasks.py"
    path.parent.mkdir(parents=True)
    path.write_text(textwrap.dedent(PROJECT), encoding="utf-8")
    graph = load_graph(tmp_path)
    return run_plan(
        build_plan(graph), project_root=tmp_path, execution=CTX, table_io=InMemoryTableIO(), revision="abc",
        concurrency=1, **options,  # type: ignore[arg-type]
    )  # fmt: skip


def test_no_task_starts_after_the_ceiling(tmp_path: Path) -> None:
    report = run(tmp_path, ceiling=15, clock=Clock(10))
    states = {r.task_id: (r.state, r.reason) for r in report.results}
    assert states["main.sales.first"][0] == "succeeded"
    assert states["main.sales.second"] == ("not-run", "ceiling of 15 s reached")


def test_a_run_within_its_ceiling_runs_every_task(tmp_path: Path) -> None:
    report = run(tmp_path, ceiling=100, clock=Clock(1))
    assert {r.state for r in report.results} == {"succeeded"}


def test_a_ceiling_must_be_positive(tmp_path: Path) -> None:
    with pytest.raises(ValidationError, match="ceiling"):
        run(tmp_path, ceiling=0)
