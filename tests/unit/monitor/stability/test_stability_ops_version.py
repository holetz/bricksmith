"""The stability operations expose a cheap data version: the latest finished run and the latest decisions."""
# ruff: noqa: PT018 - dense assertions

from __future__ import annotations

import re
from typing import Any

from bricksmith.monitor.stability.ops import Operations


class _Sql:
    def __init__(self, answers: dict[str, object]) -> None:
        self.answers, self.calls = answers, []

    def run(self, statement: str, params: Any = None) -> list[dict[str, Any]]:  # noqa: ANN401, ARG002
        self.calls.append(statement)
        parts = re.findall(r"\(SELECT MAX\(`\w+`\) FROM (\S+)\) AS `(p\d)`", statement)
        return [{alias: next((v for t, v in self.answers.items() if t in table), None) for table, alias in parts}]


def test_the_version_joins_the_latest_run_decision_and_mark_timestamps() -> None:
    sql = _Sql({"stability_runs": "2026-02-01T10", "stability_actions": "2026-02-01T11", "stability_marks": None})
    version = Operations(sql, "main.mon").version()
    assert version == "2026-02-01T10|2026-02-01T11|"
    assert len(sql.calls) == 1 and "`finished_at`" in sql.calls[0] and "stability_runs" in sql.calls[0]


def test_with_serving_the_run_part_is_the_serving_stamp() -> None:
    sql = _Sql({"stability_serving_status": "2026-02-01T12", "stability_actions": "a", "stability_marks": "m"})
    assert Operations(sql, "main.mon", serving=True).version() == "2026-02-01T12|a|m"
    assert "`served_at`" in sql.calls[0] and "stability_serving_status" in sql.calls[0]


def test_an_empty_answer_is_an_empty_part_never_an_error() -> None:
    assert Operations(_Sql({}), "main.mon").version() == "||"


def test_the_version_moves_when_a_decision_is_written() -> None:
    answers: dict[str, object] = {"stability_actions": "t1"}
    ops = Operations(_Sql(answers), "main.mon")
    before = ops.version()
    answers["stability_actions"] = "t2"
    assert ops.version() != before


def test_the_version_is_one_statement() -> None:
    sql = _Sql({"stability_runs": "r", "stability_actions": "a", "stability_marks": "m"})
    assert Operations(sql, "main.mon").version() == "r|a|m"
    assert len(sql.calls) == 1 and sql.calls[0].count("SELECT MAX(") == 3 and sql.calls[0].startswith("SELECT (SELECT")
