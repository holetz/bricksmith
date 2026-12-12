"""Workspace tools with fakes: run diagnosis, table freshness and the guarded query; refusals never reach a runner."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from bricksmith.errors import ValidationError
from bricksmith.mcp.server import Server, build_parser, build_tools
from bricksmith.mcp.workspace import Workspace, workspace_tools
from bricksmith.monitor.errors import MonitorError

NOW = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)


class Recorder:
    """A runner factory that records statements and answers with canned rows."""

    def __init__(self, rows: list[dict[str, Any]] | None = None, error: Exception | None = None) -> None:
        self.rows = rows or []
        self.error = error
        self.statements: list[str] = []
        self.warehouses: list[str] = []

    def __call__(self, client: object, warehouse: str) -> Any:  # noqa: ANN401
        assert client == "client"
        self.warehouses.append(warehouse)

        def run(statement: str) -> list[dict[str, Any]]:
            self.statements.append(statement)
            if self.error is not None:
                raise self.error
            return self.rows

        return run


def workspace(recorder: Recorder, warehouse: str | None = "wh-1", built: list[int] | None = None) -> Workspace:
    def factory() -> str:
        if built is not None:
            built.append(1)
        return "client"

    return Workspace(factory, warehouse, runner=recorder, clock=lambda: NOW)


def call(server: Server, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    reply = server.handle({"jsonrpc": "2.0", "id": 9, "method": "tools/call",
                           "params": {"name": name, "arguments": arguments}})  # fmt: skip
    assert reply is not None
    return reply["result"]


def test_query_runs_the_guarded_statement_with_a_row_cap() -> None:
    recorder = Recorder([{"x": "1"}, {"x": "2"}])
    server = Server(workspace_tools(workspace(recorder)))
    result = call(server, "query", {"sql": "SELECT x FROM lake.shop.visits;", "limit": 2})
    assert result["structuredContent"] == {"rows": [{"x": "1"}, {"x": "2"}], "row_count": 2, "limit": 2,
                                           "truncated": True}  # fmt: skip
    assert recorder.statements == ["SELECT * FROM (\nSELECT x FROM lake.shop.visits\n) AS q LIMIT 2"]
    assert recorder.warehouses == ["wh-1"]


@pytest.mark.parametrize("sql", ["DROP TABLE t", "SELECT 1; DELETE FROM t", "UPDATE t SET a = 1", "USE lake"])
def test_refused_statements_never_reach_the_runner(sql: str) -> None:
    recorder, built = Recorder(), []
    server = Server(workspace_tools(workspace(recorder, built=built)))
    result = call(server, "query", {"sql": sql})
    assert result["isError"] is True
    assert "query refused" in result["content"][0]["text"]
    assert recorder.statements == []
    assert built == []


def test_query_without_a_warehouse_is_refused_before_connecting() -> None:
    recorder, built = Recorder(), []
    result = call(Server(workspace_tools(workspace(recorder, warehouse="  ", built=built))), "query",
                  {"sql": "SELECT 1"})  # fmt: skip
    assert result["isError"] is True
    assert "--warehouse" in result["content"][0]["text"]
    assert built == []


def test_a_failed_statement_is_an_error_result_without_the_runner_prefix() -> None:
    recorder = Recorder(error=MonitorError("stability sql: statement failed: TABLE_OR_VIEW_NOT_FOUND"))
    result = call(Server(workspace_tools(workspace(recorder))), "query", {"sql": "SELECT 1"})
    assert result == {"content": [{"type": "text", "text": "statement failed: TABLE_OR_VIEW_NOT_FOUND"}],
                      "isError": True}  # fmt: skip


def test_freshness_skips_maintenance_and_judges_the_age() -> None:
    hour = int(NOW.timestamp()) - 3600
    rows = [
        {"operation": "OPTIMIZE", "epoch": str(hour + 600), "version": "7"},
        {"operation": "WRITE", "epoch": str(hour), "version": "6"},
    ]
    recorder = Recorder(rows)
    server = Server(workspace_tools(workspace(recorder)))
    result = call(server, "table_freshness", {"table": "lake.shop.visits", "max_age_seconds": 1800})
    data = result["structuredContent"]
    assert data["operation"] == "WRITE"
    assert data["version"] == 6
    assert data["age_seconds"] == 3600.0
    assert data["last_modified"] == "2026-03-01T11:00:00+00:00"
    assert data["freshness"]["status"] == "stale"
    assert "DESCRIBE HISTORY `lake`.`shop`.`visits`" in recorder.statements[0]
    fresh = call(server, "table_freshness", {"table": "lake.shop.visits", "max_age_seconds": 7200})
    assert fresh["structuredContent"]["freshness"]["status"] == "ready"


def test_freshness_without_a_data_change_is_unavailable_not_stale() -> None:
    recorder = Recorder([{"operation": "VACUUM END", "epoch": "100", "version": "1"}])
    result = call(Server(workspace_tools(workspace(recorder))), "table_freshness",
                  {"table": "lake.shop.visits", "max_age_seconds": 60})  # fmt: skip
    data = result["structuredContent"]
    assert data["last_modified"] is None
    assert data["freshness"]["status"] == "unavailable"
    assert "no data-changing entry" in data["note"]


def test_freshness_refuses_a_name_that_is_not_an_identifier() -> None:
    recorder = Recorder()
    result = call(Server(workspace_tools(workspace(recorder))), "table_freshness", {"table": "t; DROP TABLE x"})
    assert result["isError"] is True
    assert recorder.statements == []


def test_run_diagnosis_reads_the_run_through_the_jobs_api() -> None:
    failed = SimpleNamespace(result_state="FAILED", life_cycle_state="TERMINATED", state_message="boom")
    task = SimpleNamespace(task_key="load", run_id=22, state=failed, attempt_number=0)
    run = SimpleNamespace(job_id=5, state=failed, run_page_url="https://example.invalid/run/11", tasks=[task])
    output = SimpleNamespace(error="ValueError: bad input", error_trace="Traceback\nValueError: bad input", logs="")
    jobs = SimpleNamespace(get_run=lambda **_: run, get_run_output=lambda **_: output)
    client = SimpleNamespace(jobs=jobs)
    server = Server(workspace_tools(Workspace(lambda: client, None)))
    data = call(server, "run_diagnosis", {"run_id": 11})["structuredContent"]
    assert data["run_id"] == 11
    assert data["state"] == "failed"
    assert [t["task_key"] for t in data["failed_tasks"]] == ["load"]
    assert "ValueError: bad input" in data["failed_tasks"][0]["message"]
    refused = call(server, "run_diagnosis", {"run_id": 0})
    assert refused["isError"] is True


def test_the_client_is_built_once_and_only_when_needed() -> None:
    built: list[int] = []
    space = workspace(Recorder([{"x": "1"}]), built=built)
    assert built == []
    space.query({"sql": "SELECT 1"})
    space.query({"sql": "SELECT 2"})
    assert built == [1]


def test_the_server_exposes_its_tools_without_connecting_and_only_the_export_writes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("BRICKSMITH_WAREHOUSE_ID", "wh-env")
    args = build_parser().parse_args(["--profile", "Nowhere"])
    assert args.warehouse == "wh-env"
    tools = build_tools(args)
    sustain = {"routine_status", "platform_search", "cost_overview", "runs_recent"}
    assert [t.name for t in tools if t.name not in sustain] == ["graph_lookup", "lineage_lookup", "catalog_lookup", "evidence_lookup",
                                       "run_diagnosis", "table_freshness", "query", "table_profile",
                                       "table_compare", "table_export", "genie_ask", "genie_agents",
                                       "genie_last_benchmark", "genie_usage"]  # fmt: skip
    assert [t.name for t in tools if not t.describe()["annotations"]["readOnlyHint"]] == ["table_export"]


def test_workspace_errors_are_validation_errors() -> None:
    with pytest.raises(ValidationError, match="limit"):
        workspace(Recorder()).query({"sql": "SELECT 1", "limit": 5000})
