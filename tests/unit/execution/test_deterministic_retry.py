"""A listed deterministic error condition fails on its first attempt; anything else keeps the retry policy."""

from __future__ import annotations

import textwrap
from typing import TYPE_CHECKING

import pytest

from bricksmith.context import ExecutionContext
from bricksmith.errors import ConfigError
from bricksmith.graph import load_graph
from bricksmith.plan import build_plan
from bricksmith.runner import InMemoryTableIO, RetryPolicy, apply_plan
from bricksmith.runner.retry_class import (
    DETERMINISTIC_CONDITIONS,
    DETERMINISTIC_ERROR,
    deterministic_condition,
    error_condition,
)
from bricksmith.runner.service import deterministic_conditions
from bricksmith.tasks import Task

if TYPE_CHECKING:
    from pathlib import Path

    from bricksmith.runner.report import TaskResult

CTX = ExecutionContext(environment="test", parameters={})
SOURCE = """
    from bricksmith.tasks import Task

    class Solo(Task):
        def run(self, ctx):
            pass
"""


class EngineError(Exception):
    """An engine error that exposes its condition the way PySpark errors do."""

    def __init__(self, condition: str, message: str = "engine said no") -> None:
        super().__init__(message)
        self.condition = condition

    def getCondition(self) -> str:  # noqa: N802 - the engine's accessor name
        return self.condition


class LegacyEngineError(Exception):
    """An older engine error with only ``getErrorClass``."""

    def getErrorClass(self) -> str:  # noqa: N802 - the engine's accessor name
        return "UNRESOLVED_COLUMN.WITH_SUGGESTION"


def _project(tmp_path: Path) -> Path:
    folder = tmp_path / "catalogs" / "main" / "sales"
    folder.mkdir(parents=True)
    (folder / "solo.py").write_text(textwrap.dedent(SOURCE), encoding="utf-8")
    return tmp_path


def _run(tmp_path: Path, error: Exception, calls: list[int], policy: RetryPolicy | None = None) -> TaskResult:
    root = _project(tmp_path)
    graph = load_graph(root)
    plan = build_plan(graph)

    def loader(*_: object) -> type[Task]:
        class Body(Task):
            def run(self, ctx: object) -> None:  # noqa: ARG002 - the task API
                calls.append(1)
                raise error

        return Body

    report = apply_plan(
        plan, graph, project_root=root, execution=CTX, table_io=InMemoryTableIO(),
        retry=policy or RetryPolicy(max_attempts=3), sleep=lambda _: None, loader=loader,
    )  # fmt: skip
    return report.results[0]


@pytest.mark.parametrize(
    "error",
    [
        EngineError("INSUFFICIENT_PERMISSIONS"),
        EngineError("PERMISSION_DENIED"),
        LegacyEngineError("cannot resolve"),
        RuntimeError("[DELTA_NOT_NULL_CONSTRAINT_VIOLATED] NOT NULL constraint violated for column: id."),
        RuntimeError("[DELTA_EXCEED_CHAR_VARCHAR_LIMIT] Value exceeds char/varchar type length limitation."),
    ],
)
def test_a_listed_condition_fails_with_attempt_one(tmp_path: Path, error: Exception) -> None:
    calls: list[int] = []

    result = _run(tmp_path, error, calls)

    assert calls == [1]
    assert (result.state, result.attempts, result.reason) == ("failed", 1, "deterministic failure")
    assert result.error is not None
    assert result.error["code"] == DETERMINISTIC_ERROR
    assert result.error["condition"] in DETERMINISTIC_CONDITIONS


def test_an_unlisted_error_retries(tmp_path: Path) -> None:
    calls: list[int] = []

    result = _run(tmp_path, EngineError("TEMPORARILY_UNAVAILABLE"), calls)

    assert calls == [1, 1, 1]
    assert (result.state, result.attempts) == ("failed", 3)
    assert result.error is not None
    assert result.error["code"] != DETERMINISTIC_ERROR


def test_a_project_condition_extends_the_list(tmp_path: Path) -> None:
    calls: list[int] = []
    policy = RetryPolicy(max_attempts=3, deterministic=(*DETERMINISTIC_CONDITIONS, "MY_RULE"))

    result = _run(tmp_path, EngineError("MY_RULE.SUB"), calls, policy)

    assert calls == [1]
    assert result.error is not None
    assert result.error["condition"] == "MY_RULE"


def test_the_condition_is_read_through_the_chain() -> None:
    outer = RuntimeError("task wrapper")
    outer.__cause__ = EngineError("UNRESOLVED_COLUMN.WITH_SUGGESTION")

    assert error_condition(outer) == "UNRESOLVED_COLUMN.WITH_SUGGESTION"
    assert deterministic_condition(outer) == "UNRESOLVED_COLUMN"


def test_a_condition_matches_whole_segments_only() -> None:
    assert deterministic_condition(EngineError("UNRESOLVED_COLUMNS_EXTRA")) is None
    assert deterministic_condition(RuntimeError("no condition at all")) is None
    assert error_condition(RuntimeError("no condition at all")) is None


def test_the_project_extends_the_list_in_bricksmith_toml(tmp_path: Path) -> None:
    (tmp_path / "bricksmith.toml").write_text('[run]\ndeterministic_errors = ["my_rule"]\n', encoding="utf-8")

    conditions = deterministic_conditions(tmp_path)

    assert conditions[: len(DETERMINISTIC_CONDITIONS)] == DETERMINISTIC_CONDITIONS
    assert conditions[-1] == "MY_RULE"


def test_without_a_setting_the_default_list_holds(tmp_path: Path) -> None:
    assert deterministic_conditions(tmp_path) == DETERMINISTIC_CONDITIONS
    (tmp_path / "bricksmith.toml").write_text("[project]\nname = 'x'\n", encoding="utf-8")
    assert deterministic_conditions(tmp_path) == DETERMINISTIC_CONDITIONS


@pytest.mark.parametrize("value", ['"ONE"', "[1]", '[""]'])
def test_a_malformed_setting_is_refused(tmp_path: Path, value: str) -> None:
    (tmp_path / "bricksmith.toml").write_text(f"[run]\ndeterministic_errors = {value}\n", encoding="utf-8")

    with pytest.raises(ConfigError, match="deterministic_errors"):
        deterministic_conditions(tmp_path)
