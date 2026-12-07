"""A run's cost ceiling: once the measured cost passes it no task starts and the alert is delivered (synthetic)."""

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

    from bricksmith.ops.notify import AlertEvent
    from bricksmith.runner.report import RunReport

CTX = ExecutionContext(environment="test", parameters={})
PROJECT = """
    from bricksmith.tasks import Task


    class Alpha(Task):
        outputs = "alpha"

        def run(self, ctx):
            ctx.write("alpha", [1])


    class Beta(Task):
        outputs = "beta"
        reads = ("main.shop.alpha",)

        def run(self, ctx):
            ctx.write("beta", [2])
"""


class Meter:
    """A measured cost that grows by ``step`` each time it is read."""

    def __init__(self, step: float) -> None:
        self.spent, self.step = 0.0, step

    def __call__(self) -> float:
        self.spent += self.step
        return self.spent


class Inbox:
    """A notifier that keeps every alert it is handed."""

    def __init__(self) -> None:
        self.alerts: list[AlertEvent] = []

    def notify(self, alert: AlertEvent) -> tuple[()]:
        self.alerts.append(alert)
        return ()


def run(tmp_path: Path, **options: object) -> RunReport:
    path = tmp_path / "catalogs/main/shop/tasks.py"
    path.parent.mkdir(parents=True)
    path.write_text(textwrap.dedent(PROJECT), encoding="utf-8")
    graph = load_graph(tmp_path)
    return run_plan(
        build_plan(graph), project_root=tmp_path, execution=CTX, table_io=InMemoryTableIO(), revision="abc",
        concurrency=1, **options,  # type: ignore[arg-type]
    )  # fmt: skip


def test_no_task_starts_once_the_measured_cost_passes_the_ceiling(tmp_path: Path) -> None:
    inbox = Inbox()
    report = run(tmp_path, cost_ceiling=15, measured_cost=Meter(10), notifier=inbox)
    states = {r.task_id: (r.state, r.reason) for r in report.results}
    assert states["main.shop.alpha"][0] == "succeeded"
    assert states["main.shop.beta"] == ("not-run", "cost ceiling of 15 reached")
    assert [(a.kind, a.severity) for a in inbox.alerts] == [("run_cost_ceiling", "critical")]
    assert inbox.alerts[0].details == {"measured": 20.0, "ceiling": 15.0}


def test_a_run_within_its_cost_ceiling_runs_every_task(tmp_path: Path) -> None:
    inbox = Inbox()
    report = run(tmp_path, cost_ceiling=100, measured_cost=Meter(1), notifier=inbox)
    assert {r.state for r in report.results} == {"succeeded"}
    assert inbox.alerts == []


def test_the_ceiling_stops_without_a_notifier(tmp_path: Path) -> None:
    report = run(tmp_path, cost_ceiling=5, measured_cost=Meter(10))
    assert {r.reason for r in report.results} == {"cost ceiling of 5 reached"}


@pytest.mark.parametrize("ceiling", [0, -1.0])
def test_a_cost_ceiling_must_be_positive(tmp_path: Path, ceiling: float) -> None:
    with pytest.raises(ValidationError, match="cost_ceiling must be positive"):
        run(tmp_path, cost_ceiling=ceiling, measured_cost=Meter(1))


def test_a_cost_ceiling_needs_a_measure(tmp_path: Path) -> None:
    with pytest.raises(ValidationError, match="needs measured_cost"):
        run(tmp_path, cost_ceiling=10)
