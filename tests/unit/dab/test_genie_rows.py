"""Genie usage rows from the declared tables: resolution by kind, the bounded statement and the budgets."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.dab import genie_rows as rows
from bricksmith.errors import UsageError, ValidationError
from bricksmith.monitor.genie_cost import GenieBudget
from bricksmith.tasks.genie_usage import SCHEMAS, TEXT_COLUMNS

if TYPE_CHECKING:
    from pathlib import Path

NOW = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)
DECLARATIONS = {
    "messages": 'usage = "messages"',
    "benchmarks": 'usage = "benchmarks"\n    usage_history = "history"',
    "feedback": 'usage = "feedback"',
    "agent_cost": 'usage = "agent_cost"\n    usage_warehouses = ("w1",)',
}


def project(root: Path, kinds: tuple[str, ...] = tuple(DECLARATIONS)) -> Path:
    (root / "bricksmith.toml").write_text('[targets.dev]\nschema_prefix = "dev_"\n', encoding="utf-8")
    folder = root / "catalogs" / "ops" / "usage"
    folder.mkdir(parents=True)
    for kind in kinds:
        body = DECLARATIONS[kind]
        (folder / f"{kind}.py").write_text(
            f"from bricksmith.tasks import GenieUsageTable\n\n\nclass {kind.title().replace('_', '')}"
            f"(GenieUsageTable):\n    {body}\n",
            encoding="utf-8",
        )
    return root


class Runner:
    def __init__(self, result: list[dict[str, Any]] | None = None) -> None:
        self.calls: list[tuple[str, dict[str, object]]] = []
        self.result = result or []

    def run(self, statement: str, params: dict[str, object] | None = None) -> list[dict[str, Any]]:
        self.calls.append((statement, dict(params or {})))
        return self.result


def test_resolve_returns_each_kinds_physical_table_for_the_target(tmp_path: Path) -> None:
    found = rows.resolve(project(tmp_path), target="dev")
    assert found.tables == {
        "messages": "ops.dev_usage.messages",
        "benchmarks": "ops.dev_usage.benchmarks",
        "feedback": "ops.dev_usage.feedback",
        "agent_cost": "ops.dev_usage.agent_cost",
    }
    assert found.missing() == ()


def test_a_missing_kind_is_reported_by_name(tmp_path: Path) -> None:
    found = rows.resolve(project(tmp_path, ("messages", "agent_cost")))
    assert found.missing() == ("benchmarks", "feedback")
    with pytest.raises(UsageError, match="kind benchmarks, feedback"):
        found.require(rows.KINDS)


def test_two_tables_of_one_kind_name_both_tasks(tmp_path: Path) -> None:
    project(tmp_path, ("messages",))
    (tmp_path / "catalogs" / "ops" / "usage" / "again.py").write_text(
        'from bricksmith.tasks import GenieUsageTable\n\n\nclass Again(GenieUsageTable):\n    usage = "messages"\n',
        encoding="utf-8",
    )
    with pytest.raises(ValidationError, match=r"usage = 'messages'") as caught:
        rows.resolve(tmp_path)
    assert "again" in caught.value.message.lower()
    assert "messages" in caught.value.message.lower()


def test_no_declaration_resolves_nothing(tmp_path: Path) -> None:
    assert rows.resolve(tmp_path).tables == {}


@pytest.mark.parametrize("kind", rows.KINDS)
def test_the_statement_never_selects_a_text_column(kind: str) -> None:
    text = rows.statement(kind, "main.ops.t")
    assert not set(TEXT_COLUMNS[kind]) & set(rows.READ_COLUMNS[kind])
    assert set(rows.READ_COLUMNS[kind]) <= set(SCHEMAS[kind])
    assert "`main`.`ops`.`t`" in text
    assert ":since" in text
    assert "SELECT *" not in text


def test_a_table_name_that_is_not_a_plain_triple_is_refused() -> None:
    with pytest.raises(ValidationError, match=r"not a catalog\.schema\.table"):
        rows.statement("messages", "main.ops.t`; DROP TABLE x --")


def test_load_runs_one_parameterised_statement_and_returns_the_rows() -> None:
    runner = Runner([{"space_id": "s1"}])
    tables = rows.UsageTables({"messages": "main.ops.messages", "agent_cost": "main.ops.cost"})
    assert rows.load(runner, tables, "messages", since=NOW) == [{"space_id": "s1"}]  # type: ignore[arg-type]
    rows.load(runner, tables, "agent_cost", since=NOW)  # type: ignore[arg-type]
    assert runner.calls[0][1] == {"since": NOW.isoformat()}
    assert runner.calls[1][1] == {"since": "2026-12-08"}
    assert "CAST(:since AS DATE)" in runner.calls[1][0]


def test_load_of_an_undeclared_kind_is_a_usage_error() -> None:
    with pytest.raises(UsageError, match="kind feedback"):
        rows.load(Runner(), rows.UsageTables({}), "feedback", since=NOW)  # type: ignore[arg-type]


def test_budgets_follow_the_key_to_every_deployed_id() -> None:
    declared = (GenieBudget("sales", 500, (0.8, 1.0)), GenieBudget("sp9", 10), GenieBudget("other", 1))
    found = rows.budgets_for(declared, "sales", ["sp1", "sp9"])
    assert [(b.agent, b.monthly) for b in found] == [("sp1", 500), ("sp9", 500), ("sp9", 10)]
    assert [b.agent for b in rows.budgets_for(declared, "sales", [])] == ["sales"]
    assert rows.budgets_for((), "sales", ["sp1"]) == ()
