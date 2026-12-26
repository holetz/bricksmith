"""Model monitoring workspace operations over a fake SQL runner, and the protocol both monitors satisfy."""
# ruff: noqa: PT018 - dense assertions

from __future__ import annotations

from typing import Any

import pytest

from bricksmith.monitor.errors import MonitorError
from bricksmith.monitor.model.actions import action_row
from bricksmith.monitor.model.alerts import replay_alerts
from bricksmith.monitor.model.ops import ModelOperations
from bricksmith.monitor.model.tables import ALERTS, RESULTS, SCHEMAS
from bricksmith.monitor.operations import Operations as OperationsProtocol
from bricksmith.monitor.stability.ops import Operations as StabilityOperations

NOW = "2026-02-01T10:00:00+00:00"


class FakeSql:
    def __init__(self, rows: list[dict[str, Any]] | None = None) -> None:
        self.calls: list[tuple[str, dict[str, object]]] = []
        self.rows = rows or []

    def run(self, statement: str, params: Any = None) -> list[dict[str, Any]]:  # noqa: ANN401
        self.calls.append((statement, dict(params or {})))
        return self.rows


def test_stability_operations_satisfy_the_shared_protocol() -> None:
    ops: OperationsProtocol = StabilityOperations(FakeSql(), "main.mon", now=lambda: NOW)
    assert isinstance(ops, OperationsProtocol)


def test_stability_decide_writes_the_act_row() -> None:
    sql = FakeSql()
    ops = StabilityOperations(sql, "main.mon", now=lambda: NOW)
    row = ops.decide("orders", alert_id="a1", action="analysis", reason="looking", author="ana")
    assert row["alert_id"] == "a1" and row["author"] == "ana"
    assert sql.calls and sql.calls[0][1]["alert_id"] == "a1"


def _ops(sql: FakeSql) -> ModelOperations:
    return ModelOperations(sql, "main.mon", now=lambda: NOW)


def test_model_operations_satisfy_the_shared_protocol() -> None:
    assert isinstance(_ops(FakeSql()), OperationsProtocol)


def test_status_reads_the_status_view_worst_first() -> None:
    sql = FakeSql([{"model": "m"}])
    assert _ops(sql).status() == [{"model": "m"}]
    statement, params = sql.calls[0]
    assert (
        statement.startswith("SELECT `model`, `model_version`")
        and "FROM main.mon.model_monitoring_model_status" in statement
    )
    assert "ORDER BY `light_rank` DESC" in statement and params == {}


def test_series_filters_are_parameters_and_unknown_filters_are_refused() -> None:
    sql = FakeSql()
    _ops(sql).series("m'; DROP", metric="psi", column="score")
    statement, params = sql.calls[0]
    assert "FROM main.mon.model_monitoring_latest" in statement
    assert "WHERE `model` = :model AND `metric` = :metric AND `column` = :column" in statement
    assert params == {"model": "m'; DROP", "metric": "psi", "column": "score"} and "DROP" not in statement
    assert all(f"`{c}`" in statement for c in SCHEMAS[RESULTS])
    with pytest.raises(MonitorError, match="unknown filter"):
        _ops(sql).series("m", bogus="x")
    with pytest.raises(MonitorError, match="model is required"):
        _ops(sql).series(" ")


def test_alerts_actions_and_runs_read_their_tables() -> None:
    sql = FakeSql()
    ops = _ops(sql)
    ops.alerts("m")
    ops.alerts()
    ops.actions("m")
    ops.runs("m", limit=3)
    texts = [c[0] for c in sql.calls]
    assert "FROM main.mon.model_monitoring_open_alerts WHERE `model` = :model ORDER BY `severity_rank` DESC" in texts[0]
    assert "WHERE" not in texts[1] and all(f"`{c}`" in texts[0] for c in SCHEMAS[ALERTS])
    assert "FROM main.mon.model_monitoring_actions WHERE `model` = :model ORDER BY `created_at` DESC" in texts[2]
    assert "FROM main.mon.model_monitoring_runs" in texts[3] and texts[3].endswith("LIMIT 3")
    assert sql.calls[3][1] == {"model": "m"}


def test_act_appends_the_row_the_cli_builds_with_named_parameters() -> None:
    sql = FakeSql()
    row = _ops(sql).act(model="m", alert_id="a1", action="risk_accepted", reason="r'; x", author="ana",
                        valid_until="2026-02-05")  # fmt: skip
    expected = action_row(model="m", alert_id="a1", action="risk_accepted", reason="r'; x", author="ana",
                          created_at=NOW, valid_until="2026-02-05")  # fmt: skip
    assert row == expected
    statement, params = sql.calls[0]
    assert statement.startswith("INSERT INTO main.mon.model_monitoring_actions (") and "r'; x" not in statement
    assert "CAST(:valid_until AS DATE)" in statement and params == {c: row[c] for c in SCHEMAS["actions"]}


def test_act_refuses_what_the_shared_validation_refuses_and_writes_nothing() -> None:
    sql = FakeSql()
    with pytest.raises(MonitorError):
        _ops(sql).act(model="m", alert_id="a1", action="risk_accepted", reason="r", author="ana")
    with pytest.raises(MonitorError):
        _ops(sql).decide("m", alert_id="a1", action="nonsense", reason="r", author="ana")
    assert sql.calls == []


def test_decide_is_act_with_the_entity_first() -> None:
    sql = FakeSql()
    row = _ops(sql).decide("m", alert_id="a1", action="analysis", reason="r", author="ana")
    assert row["model"] == "m" and row["author"] == "ana" and len(sql.calls) == 1


class TableSql(FakeSql):
    """Answers each read with the rows of the table named in the statement, as the warehouse returns text."""

    def __init__(self, tables: dict[str, list[dict[str, Any]]]) -> None:
        super().__init__()
        self.tables = tables

    def run(self, statement: str, params: Any = None) -> list[dict[str, Any]]:  # noqa: ANN401
        super().run(statement, params)
        for name, rows in self.tables.items():
            if f"FROM main.mon.model_monitoring_{name} " in statement + " ":
                return rows
        return []


def _stored() -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    results = [
        {"model": "m", "model_version": "1", "run_id": "r1", "monitoring_period": "2026-01", "data_period": "2026-01",
         "segment": "", "column": "score", "metric": "psi", "family": "score_psi", "value": "0.3", "light": "red",
         "rows": "500", "reason": ""},
    ]  # fmt: skip
    runs = [{"run_id": "r1", "model": "m", "status": "success", "finished_at": "2026-03-01"}]
    return results, runs


def test_replay_matches_the_core_replay_over_the_stored_rows() -> None:
    results, runs = _stored()
    sql = TableSql({"results": results, "runs": runs, "actions": []})
    alerts = _ops(sql).replay("m", as_of="2026-02-01")
    typed = [{**results[0], "value": 0.3, "rows": 500}]
    _, expected = replay_alerts(typed, runs, created_at=NOW, actions=[], as_of="2026-02-01")
    assert alerts == expected and alerts and alerts[0]["severity"] == "critical"
    assert all(s.startswith("SELECT") for s, _ in sql.calls)  # a replay writes nothing
    assert all(p == {"model": "m"} for _, p in sql.calls)


def test_replay_folds_a_stored_action_into_the_alert_state() -> None:
    results, runs = _stored()
    first = _ops(TableSql({"results": results, "runs": runs, "actions": []})).replay("m", as_of="2026-02-01")[0]
    act = action_row(model="m", alert_id=first["alert_id"], action="closed", reason="fixed", author="ana",
                     created_at=NOW)  # fmt: skip
    closed = _ops(TableSql({"results": results, "runs": runs, "actions": [act]})).replay("m", as_of="2026-02-01")
    assert closed[0]["state"] == "closed"
    with pytest.raises(MonitorError, match="model is required"):
        _ops(FakeSql()).replay(" ")


def test_rerun_starts_the_project_job_and_needs_a_jobs_client_and_a_numeric_id() -> None:
    started: list[dict[str, Any]] = []

    class Jobs:
        def run_now(self, **kwargs: Any) -> Any:  # noqa: ANN401
            started.append(kwargs)
            return type("Run", (), {"run_id": 3})()

    ops = ModelOperations(FakeSql(), "main.mon", jobs=Jobs(), now=lambda: NOW)
    assert ops.rerun("42") == {"job_id": 42, "run_id": 3} and started == [{"job_id": 42}]
    with pytest.raises(MonitorError, match="job id must be a number") as refused:
        ops.rerun("s3cr3t")
    assert "s3cr3t" not in refused.value.message  # it may come from a setting, and the portal answers with this text
    with pytest.raises(MonitorError, match="needs a jobs client"):
        _ops(FakeSql()).rerun(42)
    assert started == [{"job_id": 42}]
