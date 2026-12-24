"""The two figures of the monitoring overview: one statement each, and what they say when the tables hold little."""

from __future__ import annotations

from typing import Any

import pytest

from bricksmith.monitor.errors import MonitorError
from bricksmith.monitor.model.ops import ModelOperations
from bricksmith.monitor.operations import RESPONSE_DAYS, RESPONSE_MINIMUM
from bricksmith.monitor.stability.ops import Operations

NOW = "2026-05-31T10:00:00+00:00"
MISSING = (
    "[UNRESOLVED_COLUMN.WITH_SUGGESTION] A column, variable, or function parameter with name `{}` cannot be resolved."
)


class FakeSql:
    def __init__(self, rows: list[dict[str, Any]] | None = None, error: str = "") -> None:
        self.rows, self.error = rows or [], error
        self.calls: list[tuple[str, dict[str, object]]] = []

    def run(self, statement: str, params: Any = None) -> list[dict[str, Any]]:  # noqa: ANN401
        self.calls.append((statement, dict(params or {})))
        if self.error:
            raise MonitorError(self.error)
        return self.rows


def _all(sql: FakeSql) -> tuple[Operations, ModelOperations]:
    return Operations(sql, "main.mon", now=lambda: NOW), ModelOperations(sql, "main.mon", now=lambda: NOW)


def test_the_response_is_one_statement_over_ninety_days_for_both_monitors() -> None:
    sql = FakeSql([{"alerts": "7", "days": "3.0", "undated": "2"}])
    for ops in _all(sql):
        sql.calls.clear()
        assert ops.response().payload() == {
            "alerts": 7, "days": 3, "undated": 2, "started": True,
            "window_days": RESPONSE_DAYS, "minimum": RESPONSE_MINIMUM,
        }  # fmt: skip
        assert [params for _, params in sql.calls] == [{"since": "2026-03-02"}]


def test_there_is_no_median_below_the_minimum() -> None:
    row = {"alerts": str(RESPONSE_MINIMUM - 1), "days": "3.0", "undated": "0"}
    for ops in _all(FakeSql([row])):
        assert (ops.response().alerts, ops.response().days) == (RESPONSE_MINIMUM - 1, None)
    for ops in _all(FakeSql([{"alerts": "0", "days": None, "undated": "0"}])):
        assert (ops.response().alerts, ops.response().days) == (0, None)


def test_a_table_without_the_column_is_not_a_failure_and_another_error_is() -> None:
    ops, _ = _all(FakeSql(error=MISSING.format("first_seen_at")))
    assert ops.response().started is False
    ops, _ = _all(FakeSql(error=MISSING.format("l`.`cadence")))
    assert ops.behind().started is False
    for error in (
        MISSING.format("other") + " Did you mean one of `first_seen_at`, `cadence`",
        "TABLE_OR_VIEW_NOT_FOUND",
    ):
        ops, model = _all(FakeSql(error=error))
        for read in (ops.response, ops.behind, model.response):
            with pytest.raises(MonitorError):
                read()


def test_the_periods_behind_count_only_declared_cadences() -> None:
    rows = [
        {"dataset": "a", "cadence": "month", "periods": "1"},
        {"dataset": "b", "cadence": "none", "periods": "0"},
        {"dataset": "c", "cadence": "day", "periods": "4"},
        {"dataset": "d", "cadence": None, "periods": "0"},
        {"dataset": "e", "cadence": "week", "periods": "0"},
    ]
    sql = FakeSql(rows)
    found = _all(sql)[0].behind()
    assert len(sql.calls) == 1
    assert found.payload() == {
        "periods": 5, "late": ({"name": "c", "periods": 4}, {"name": "a", "periods": 1}),
        "declared": 3, "undeclared": 1, "unknown": 1, "started": True,
    }  # fmt: skip
    nothing = _all(FakeSql())[0].behind()
    assert (nothing.periods, nothing.declared, nothing.undeclared, nothing.unknown) == (0, 0, 0, 0)
