"""The model operations expose a cheap data version: the latest finished run and the latest decision."""
# ruff: noqa: PT018 - dense assertions

from __future__ import annotations

import re
from typing import Any

from bricksmith.monitor.model.ops import ModelOperations


class _Sql:
    def __init__(self, answers: dict[str, object]) -> None:
        self.answers, self.calls = answers, []

    def run(self, statement: str, params: Any = None) -> list[dict[str, Any]]:  # noqa: ANN401, ARG002
        self.calls.append(statement)
        parts = re.findall(r"\(SELECT MAX\(`\w+`\) FROM (\S+)\) AS `(p\d)`", statement)
        return [{alias: next((v for t, v in self.answers.items() if t in table), None) for table, alias in parts}]


def test_the_version_joins_the_latest_run_and_decision_timestamps() -> None:
    sql = _Sql({"model_monitoring_runs": "2026-02-01T10", "model_monitoring_actions": "2026-02-01T11"})
    assert ModelOperations(sql, "main.mon").version() == "2026-02-01T10|2026-02-01T11"
    assert len(sql.calls) == 1 and "`finished_at`" in sql.calls[0]


def test_with_serving_the_run_part_is_the_serving_stamp() -> None:
    sql = _Sql({"model_monitoring_serving_status": "s", "model_monitoring_actions": "a"})
    assert ModelOperations(sql, "main.mon", serving=True).version() == "s|a"
    assert "`served_at`" in sql.calls[0]


def test_an_empty_answer_is_an_empty_part() -> None:
    assert ModelOperations(_Sql({}), "main.mon").version() == "|"


def test_the_version_is_one_statement() -> None:
    sql = _Sql({"model_monitoring_runs": "r", "model_monitoring_actions": "a"})
    assert ModelOperations(sql, "main.mon").version() == "r|a"
    assert len(sql.calls) == 1 and sql.calls[0].count("SELECT MAX(") == 2 and sql.calls[0].startswith("SELECT (SELECT")
