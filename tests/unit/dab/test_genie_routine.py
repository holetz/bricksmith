"""The ``genie`` routine over two agents, with fake usage rows and an in-memory workspace; no warehouse."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.context import resolve_context
from bricksmith.dab import genie_doctor as doctor
from bricksmith.dab.genie_quality import RemoteSpace
from bricksmith.dab.genie_routine import run
from bricksmith.errors import ValidationError
from bricksmith.routines.model import RoutineContext
from bricksmith.routines.registry import BUILTINS, load_routine

if TYPE_CHECKING:
    from pathlib import Path

NOW = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)
USAGE = {
    "messages": 'usage = "messages"',
    "benchmarks": 'usage = "benchmarks"\n    usage_history = "history"',
    "feedback": 'usage = "feedback"',
    "agent_cost": 'usage = "agent_cost"\n    usage_warehouses = ("w1",)',
}
SPACES = """
from bricksmith.dab.genie import GenieSpaceSpec, TableSource

SOURCES = (TableSource(task="main.sales.orders"),)
SALES = GenieSpaceSpec(key="sales", title="Sales", warehouse_id="w1", sources=SOURCES)
OPS = GenieSpaceSpec(key="ops", title="Ops", warehouse_id="w1", sources=SOURCES)
"""
ORDERS = """
from bricksmith.tasks import Task


class Orders(Task):
    outputs = "orders"

    def run(self, ctx): ...
"""


def stamp(days: float) -> str:
    return (NOW - timedelta(days=days)).isoformat()


def message(space: str, index: int, *, failed: bool, age: float = 1.0, rating: str = "") -> dict[str, Any]:
    return {"space_id": space, "message_id": f"{space}-{index}", "created_at": stamp(age),
            "created_date": stamp(age)[:10], "failed": failed, "rating": rating, "has_sql": True}  # fmt: skip


class Runner:
    def __init__(self, data: dict[str, list[dict[str, Any]]]) -> None:
        self.data = data
        self.statements: list[str] = []

    def run(self, statement: str, params: object = None) -> list[dict[str, Any]]:  # noqa: ARG002
        self.statements.append(statement)
        return next(rows for kind, rows in self.data.items() if f"`usage`.`{kind}`" in statement)


class Workspace:
    def spaces(self) -> list[RemoteSpace]:
        return [RemoteSpace("s1", "Sales"), RemoteSpace("s2", "Ops")]

    def warehouse_state(self, warehouse_id: str) -> str | None:  # noqa: ARG002
        return "RUNNING"


def project(root: Path, kinds: tuple[str, ...] = tuple(USAGE), *, declare_agents: bool = True) -> Path:
    toml = '[bundle]\ngenie_spaces = ["genie/spaces.py"]\n' if declare_agents else ""
    (root / "bricksmith.toml").write_text(toml, encoding="utf-8")
    (root / "genie").mkdir()
    (root / "genie" / "spaces.py").write_text(SPACES, encoding="utf-8")
    (root / "catalogs" / "main" / "sales").mkdir(parents=True)
    (root / "catalogs" / "main" / "sales" / "orders.py").write_text(ORDERS, encoding="utf-8")
    folder = root / "catalogs" / "ops" / "usage"
    folder.mkdir(parents=True)
    for kind in kinds:
        name = kind.title().replace("_", "")
        text = f"from bricksmith.tasks import GenieUsageTable\n\n\nclass {name}(GenieUsageTable):\n    {USAGE[kind]}\n"
        (folder / f"{kind}.py").write_text(text, encoding="utf-8")
    return root


def wire(monkeypatch: pytest.MonkeyPatch, data: dict[str, list[dict[str, Any]]]) -> Runner:
    runner = Runner(data)
    monkeypatch.setattr("bricksmith.monitor.cli.genie_runner", lambda _context, _warehouse: runner)
    monkeypatch.setattr(doctor, "connect", lambda _context: (Workspace(), object()))
    return runner


def context(root: Path, **options: object) -> RoutineContext:
    execution = resolve_context(profile="p", environ={})
    return RoutineContext(root, execution, options, clock=lambda: NOW)


HEALTHY = [message("s1", i, failed=False) for i in range(10)]
BROKEN = [message("s2", i, failed=i < 5) for i in range(10)]
EMPTY: dict[str, list[dict[str, Any]]] = {"messages": [], "benchmarks": [], "feedback": [], "agent_cost": []}


def test_it_is_registered() -> None:
    assert load_routine(BUILTINS["genie"]) is run


def test_one_healthy_and_one_failing_agent_fail_the_run_with_the_agent_as_subject(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = wire(monkeypatch, {**EMPTY, "messages": [*HEALTHY, *BROKEN]})
    result = run(context(project(tmp_path)))
    assert result.state == "failed"
    failed = [f for f in result.findings if f.severity == "critical"]
    assert [(f.code, f.subject) for f in failed] == [("GD005", "ops")]
    assert "5 of 10" in failed[0].detail
    assert not [f for f in result.findings if f.subject == "sales" and f.severity == "critical"]
    assert len(runner.statements) == len(USAGE)  # every kind is read once for both agents


def test_a_check_that_answers_unknown_is_a_warning_finding(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    wire(monkeypatch, {**EMPTY, "messages": HEALTHY})
    result = run(context(project(tmp_path)))
    assert result.state == "attention"
    unknown = {(f.subject, f.code): f.severity for f in result.findings}
    assert unknown[("sales", "GD006")] == "warning"
    assert unknown[("sales", "GD004")] == "warning"
    assert all(f.severity == "warning" for f in result.findings)


def test_an_overdue_thumbs_down_is_a_critical_finding(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    old = [message("s1", 0, failed=False, age=30, rating="negative")]
    wire(monkeypatch, {**EMPTY, "messages": [*old, *HEALTHY[1:]]})
    result = run(context(project(tmp_path), max_feedback_days=7))
    found = [f for f in result.findings if f.code == "genie_feedback"]
    assert [(f.subject, f.severity) for f in found] == [("sales", "critical")]
    assert result.state == "failed"


def test_a_budget_in_the_project_file_fires_one_alert_and_the_doctor_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = project(tmp_path)
    (root / "bricksmith.toml").write_text(
        (root / "bricksmith.toml").read_text(encoding="utf-8") + "[genie.budgets.sales]\nmonthly = 10\n",
        encoding="utf-8",
    )
    cost = [{"usage_date": "2026-12-03", "space_id": "s1", "list_cost": 15.0, "complete": True, "method": "estimate"}]
    wire(monkeypatch, {**EMPTY, "messages": HEALTHY, "agent_cost": cost})
    result = run(context(root))
    codes = {(f.subject, f.code) for f in result.findings if f.severity == "critical"}
    assert codes == {("sales", "genie_budget"), ("sales", "GD006")}


def test_a_missing_table_kind_is_named_and_makes_its_checks_unknown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wire(monkeypatch, {"messages": HEALTHY})
    result = run(context(project(tmp_path, ("messages",))))
    tables = next(f for f in result.findings if f.code == "genie_tables")
    assert "benchmarks, feedback, agent_cost" in tables.detail
    assert "kind benchmarks, feedback, agent_cost" in result.summary
    assert result.state == "attention"


def test_no_declared_agent_is_ok_and_needs_no_context(tmp_path: Path) -> None:
    root = project(tmp_path, declare_agents=False)
    result = run(RoutineContext(root, None, {}, clock=lambda: NOW))
    assert (result.state, result.findings, result.summary) == ("ok", (), "no Genie agent declared")


def test_without_an_execution_context_the_run_is_unknown(tmp_path: Path) -> None:
    result = run(RoutineContext(project(tmp_path), None, {}, clock=lambda: NOW))
    assert result.state == "unknown"
    assert "explicit execution context" in result.summary


def test_the_agents_option_selects_a_subset_and_refuses_an_unknown_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wire(monkeypatch, {**EMPTY, "messages": [*HEALTHY, *BROKEN]})
    root = project(tmp_path)
    result = run(context(root, agents=["sales"]))
    assert {f.subject for f in result.findings} <= {"sales", "project"}
    assert result.state == "attention"
    with pytest.raises(ValidationError, match="nope"):
        run(context(root, agents=["nope"]))
    with pytest.raises(ValidationError, match="window_days"):
        run(context(root, window_days=0))


def test_an_unreadable_table_kind_is_a_warning_not_a_crash(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    runner = wire(monkeypatch, {**EMPTY, "messages": HEALTHY})

    def refuse(statement: str, params: object = None) -> list[dict[str, Any]]:
        if "`feedback`" in statement:
            msg = "no grant"
            raise ValidationError(msg)
        return Runner.run(runner, statement, params)

    runner.run = refuse  # type: ignore[method-assign]
    result = run(context(project(tmp_path)))
    assert any(f.code == "genie_rows" and f.subject == "feedback" for f in result.findings)
    assert result.state == "attention"
