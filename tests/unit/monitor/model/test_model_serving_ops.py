"""The model operations read the serving tables, and only when built with ``serving``."""
# ruff: noqa: PT018 - dense assertions

from __future__ import annotations

from typing import Any

import pytest

from bricksmith.monitor.errors import MonitorError
from bricksmith.monitor.model.ops import ModelOperations
from bricksmith.monitor.model.serving import SERVING_COLUMNS
from bricksmith.monitor.model.tables import ALERTS, SCHEMAS


class _Sql:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, object]]] = []

    def run(self, statement: str, params: Any = None) -> list[dict[str, Any]]:  # noqa: ANN401
        self.calls.append((statement, dict(params or {})))
        return [{"model": "churn"}]


def _ops(*, serving: bool) -> tuple[ModelOperations, _Sql]:
    sql = _Sql()
    return ModelOperations(sql, "main.mon", serving=serving), sql


def test_status_and_alerts_read_the_serving_tables() -> None:
    ops, sql = _ops(serving=True)
    assert ops.status() == [{"model": "churn"}]
    ops.alerts("churn")
    status, alerts = sql.calls[0][0], sql.calls[1][0]
    assert "FROM main.mon.model_monitoring_serving_status" in status and "`open_alerts`" in status
    assert "FROM main.mon.model_monitoring_serving_alerts" in alerts and "WHERE `model` = :model" in alerts
    assert all(f"`{c}`" in alerts for c in SCHEMAS[ALERTS])


def test_without_serving_the_reads_stay_on_the_views() -> None:
    ops, sql = _ops(serving=False)
    ops.status()
    ops.alerts()
    assert "FROM main.mon.model_monitoring_model_status" in sql.calls[0][0]
    assert "FROM main.mon.model_monitoring_open_alerts" in sql.calls[1][0]


def test_incidents_and_the_series_index_select_their_contract_columns() -> None:
    ops, sql = _ops(serving=True)
    ops.incidents("churn")
    ops.series_index()
    incidents, index = sql.calls[0][0], sql.calls[1][0]
    assert "FROM main.mon.model_monitoring_serving_incidents" in incidents
    assert all(f"`{c}`" in incidents for c in SERVING_COLUMNS["serving_incidents"][:-3])
    assert "FROM main.mon.model_monitoring_serving_series_index" in index
    assert all(f"`{c}`" in index for c in SERVING_COLUMNS["serving_series_index"][:-3])


def test_incidents_and_the_series_index_need_serving() -> None:
    ops, sql = _ops(serving=False)
    with pytest.raises(MonitorError, match="serving=True"):
        ops.incidents()
    with pytest.raises(MonitorError, match="serving=True"):
        ops.series_index()
    assert sql.calls == []
