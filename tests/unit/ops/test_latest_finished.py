"""The alerts overlay reads each entity's latest finished run with one grouped statement, never the run history."""
# ruff: noqa: PT018 - dense assertions

from __future__ import annotations

from typing import Any

import pytest

from bricksmith.monitor.model.ops import ModelOperations
from bricksmith.monitor.stability.ops import Operations


class _Sql:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def run(self, statement: str, params: Any = None) -> list[dict[str, Any]]:  # noqa: ANN401
        self.calls.append((statement, dict(params or {})))
        return [{"finished_at": "2026-02-01T10"}]


@pytest.mark.parametrize(
    ("make", "column", "table"),
    [
        (lambda sql: Operations(sql, "main.mon"), "dataset", "main.mon.stability_runs"),
        (lambda sql: ModelOperations(sql, "main.mon"), "model", "main.mon.model_monitoring_runs"),
    ],
)
def test_one_grouped_statement_per_entity_or_for_all(make: Any, column: str, table: str) -> None:  # noqa: ANN401
    sql = _Sql()
    ops = make(sql)
    assert ops.latest_finished() == [{"finished_at": "2026-02-01T10"}]
    assert ops.latest_finished("orders")
    (everyone, no_params), (one, params) = sql.calls
    for statement in (everyone, one):
        assert f"MAX(`finished_at`) AS `finished_at` FROM {table}" in statement
        assert f"GROUP BY `{column}`" in statement and "LIMIT" not in statement
    assert no_params == {} and f"`{column}` = :{column}" in one and params == {column: "orders"}
