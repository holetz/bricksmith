"""Sustainment tools: routines, platform records and impact; an absent source answers unknown, never empty."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.mcp.server import Server
from bricksmith.mcp.sustain import SustainTools, offline_sustain_tools, sustain_tools
from bricksmith.mcp.workspace import Workspace
from bricksmith.platformkb.model import Record
from bricksmith.platformkb.store import Store
from bricksmith.platformkb.triage import Triage, TriageEntry
from bricksmith.routines.ledger import JsonlLedgerStore, LedgerEntry

if TYPE_CHECKING:
    from pathlib import Path

NOW = datetime(2026, 12, 12, 12, 0, tzinfo=UTC)
ROUTINES = '[routines.platform-impact]\nevery = "7d"\n\n[routines.finops]\nevery = "1d"\n'


def server(project: Path) -> Server:
    return Server(offline_sustain_tools(project, lambda: NOW))


class Recorder:
    """A runner factory that records statements and answers with canned rows."""

    def __init__(self, rows: list[dict[str, Any]] | None = None) -> None:
        self.rows = rows or []
        self.statements: list[str] = []

    def __call__(self, _client: object, _warehouse: str) -> Any:  # noqa: ANN401
        def run(statement: str) -> list[dict[str, Any]]:
            self.statements.append(statement)
            return self.rows

        return run


def live(project: Path, client: object = "client", rows: list[dict[str, Any]] | None = None,
         warehouse: str | None = "wh-1") -> tuple[Server, Recorder]:  # fmt: skip
    recorder = Recorder(rows)
    space = Workspace(lambda: client, warehouse, runner=recorder, clock=lambda: NOW)
    return Server(sustain_tools(SustainTools(project, space, lambda: NOW))), recorder


def job(job_id: int, name: str, bundle: str = "shop") -> Any:  # noqa: ANN401
    deployment = SimpleNamespace(metadata_file_path=f"/Workspace/Users/x/.bundle/{bundle}/dev/state/metadata.json")
    return SimpleNamespace(job_id=job_id, settings=SimpleNamespace(name=name, deployment=deployment, schedule=None))


def run(run_id: int, job_id: int, start: int, result: str, life: str = "TERMINATED") -> Any:  # noqa: ANN401
    state = SimpleNamespace(life_cycle_state=life, result_state=result, state_message="boom")
    return SimpleNamespace(run_id=run_id, job_id=job_id, state=state, start_time=start, end_time=start + 90_000,
                           trigger="PERIODIC", run_page_url="https://example/x")  # fmt: skip


class FakeJobs:
    def __init__(self, jobs: list[Any], runs: dict[int, list[Any]]) -> None:
        self._jobs, self._runs = jobs, runs

    def list(self, **_: Any) -> list[Any]:  # noqa: ANN401
        return self._jobs

    def list_runs(self, job_id: int, **_: Any) -> list[Any]:  # noqa: ANN401
        return self._runs.get(job_id, [])


def call(srv: Server, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
    reply = srv.handle(
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": arguments or {}}}
    )
    assert reply is not None
    result = reply["result"]
    assert not result.get("isError"), result
    assert json.loads(result["content"][0]["text"]) == result["structuredContent"]
    return result["structuredContent"]


def record(rid: str, title: str, published: str, **fields: Any) -> Record:  # noqa: ANN401
    values: dict[str, Any] = {"stage": "unspecified", "categories": (), "runtime": None} | fields
    return Record(
        rid, "notes", title, f"https://example.org/{rid}", published, values["categories"], values["stage"],
        values["runtime"], "", "2026-12-09",
    )  # fmt: skip


def test_tools_are_read_only_with_schemas() -> None:
    tools = {t.name: t.describe() for t in offline_sustain_tools(".")}
    assert set(tools) == {"routine_status", "platform_search"}
    for tool in tools.values():
        assert tool["annotations"]["readOnlyHint"] is True
        assert tool["inputSchema"]["additionalProperties"] is False


def test_routine_status_without_declared_routines_is_unknown(tmp_path: Path) -> None:
    (tmp_path / "bricksmith.toml").write_text("", encoding="utf-8")
    answer = call(server(tmp_path), "routine_status")
    assert answer["state"] == "unknown"
    assert "[routines]" in answer["reason"]


def test_routine_status_without_a_ledger_is_unknown(tmp_path: Path) -> None:
    (tmp_path / "bricksmith.toml").write_text(ROUTINES, encoding="utf-8")
    answer = call(server(tmp_path), "routine_status")
    assert answer["state"] == "unknown"
    assert "ledger" in answer["reason"]


def test_routine_status_reports_last_run_state_and_overdue(tmp_path: Path) -> None:
    (tmp_path / "bricksmith.toml").write_text(ROUTINES, encoding="utf-8")
    store = JsonlLedgerStore.for_project(tmp_path)
    store.append(LedgerEntry("platform-impact", "2026-12-11T00:00:00+00:00", "2026-12-11T00:00:01+00:00", "ok"))
    store.append(LedgerEntry("finops", "2026-12-01T00:00:00+00:00", "2026-12-01T00:00:01+00:00", "failed"))
    answer = call(server(tmp_path), "routine_status")
    by_name = {r["name"]: r for r in answer["routines"]}
    assert by_name["platform-impact"]["overdue"] is False
    assert by_name["platform-impact"]["last_state"] == "ok"
    assert by_name["finops"]["overdue"] is True
    assert by_name["finops"]["last_state"] == "failed"
    assert answer["state"] == "overdue"
    assert answer["overdue"] == ["finops"]
    one = call(server(tmp_path), "routine_status", {"name": "platform-impact"})
    assert [r["name"] for r in one["routines"]] == ["platform-impact"]
    assert one["state"] == "ok"


def test_routine_status_refuses_an_undeclared_name(tmp_path: Path) -> None:
    (tmp_path / "bricksmith.toml").write_text(ROUTINES, encoding="utf-8")
    reply = server(tmp_path).handle(
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
         "params": {"name": "routine_status", "arguments": {"name": "nope"}}}
    )  # fmt: skip
    assert reply is not None
    assert reply["result"]["isError"] is True
    assert "not declared" in reply["result"]["content"][0]["text"]


def test_platform_search_without_a_store_is_unknown(tmp_path: Path) -> None:
    (tmp_path / "bricksmith.toml").write_text("", encoding="utf-8")
    answer = call(server(tmp_path), "platform_search", {"query": "beta"})
    assert answer["state"] == "unknown"
    assert "platform sync" in answer["reason"]


def test_platform_search_lists_searches_and_filters_by_date(tmp_path: Path) -> None:
    (tmp_path / "bricksmith.toml").write_text("", encoding="utf-8")
    Store(tmp_path / "platform").append([
        record("a", "Genie spaces are generally available", "2026-12-01"),
        record("b", "Attributed cost system table is in Beta", "2026-12-08", stage="beta"),
    ])  # fmt: skip
    srv = server(tmp_path)
    newest = call(srv, "platform_search")
    assert [r["id"] for r in newest["records"]] == ["b", "a"]
    assert call(srv, "platform_search", {"query": "genie"})["count"] == 1
    assert [r["id"] for r in call(srv, "platform_search", {"since": "2026-12-05"})["records"]] == ["b"]
    assert "impact" not in newest


def test_platform_search_with_impact_returns_untriaged_findings(tmp_path: Path) -> None:
    (tmp_path / "bricksmith.toml").write_text("", encoding="utf-8")
    store = Store(tmp_path / "platform")
    store.append([record("b", "Attributed cost system table is in Beta", "2026-12-08", stage="beta")])
    srv = server(tmp_path)
    open_report = call(srv, "platform_search", {"impact": True, "since": "2026-12-01"})["impact"]
    triaged = open_report["triaged"]
    assert triaged == 0
    for finding in open_report["findings"]:
        Triage(tmp_path / "platform").append([TriageEntry("b", finding["item"], "ack", "seen", "2026-12-12")])
    after = call(srv, "platform_search", {"impact": True, "since": "2026-12-01"})["impact"]
    assert after["findings"] == []
    assert after["triaged"] == len(open_report["findings"])


@pytest.mark.parametrize("name", ["routine_status", "platform_search"])
def test_unknown_arguments_are_refused(tmp_path: Path, name: str) -> None:
    reply = server(tmp_path).handle(
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": {"sql": "x"}}}
    )
    assert reply is not None
    assert reply["error"]["code"] == -32602


COSTS_TOML = '[costs]\ntable = "main.ops.usage_daily"\n'
USAGE_ROWS = [
    {"usage_date": "2026-12-10", "sku_name": "JOBS", "attribution": "job:etl", "quantity": "10", "list_cost": "5",
     "currency": "USD"},
    {"usage_date": "2026-12-11", "sku_name": "JOBS", "attribution": "unattributed", "quantity": "5",
     "list_cost": "2.5", "currency": "USD"},
]  # fmt: skip


def test_cost_overview_groups_spend_with_a_fixed_statement(tmp_path: Path) -> None:
    (tmp_path / "bricksmith.toml").write_text(COSTS_TOML, encoding="utf-8")
    srv, recorder = live(tmp_path, rows=USAGE_ROWS)
    answer = call(srv, "cost_overview", {"window_days": 7})
    assert answer["state"] == "ok"
    assert answer["total_list_cost"] == 7.5
    assert [r["key"] for r in answer["rows"]] == ["job:etl", "unattributed"]
    assert answer["since"] == "2026-12-06"
    expected = (
        "SELECT usage_date, sku_name, attribution, quantity, list_cost, currency "
        "FROM `main`.`ops`.`usage_daily` WHERE usage_date >= CAST('2026-12-06' AS DATE)"
    )
    assert recorder.statements == [expected]
    assert call(srv, "cost_overview", {"by": "sku"})["rows"][0]["key"] == "JOBS"


def test_cost_overview_sources_absent_answer_unknown(tmp_path: Path) -> None:
    (tmp_path / "bricksmith.toml").write_text("", encoding="utf-8")
    assert call(live(tmp_path)[0], "cost_overview")["state"] == "unknown"
    (tmp_path / "bricksmith.toml").write_text(COSTS_TOML, encoding="utf-8")
    no_warehouse = call(live(tmp_path, warehouse=None)[0], "cost_overview")
    assert no_warehouse["state"] == "unknown"
    assert "warehouse" in no_warehouse["reason"]
    empty = call(live(tmp_path, rows=[])[0], "cost_overview")
    assert empty["state"] == "unknown"
    assert "no usage rows" in empty["reason"]


@pytest.mark.parametrize("arguments", [{"window_days": 0}, {"window_days": 400}, {"by": "user"}])
def test_cost_overview_refuses_a_bad_window_or_grouping(tmp_path: Path, arguments: dict[str, Any]) -> None:
    (tmp_path / "bricksmith.toml").write_text(COSTS_TOML, encoding="utf-8")
    reply = live(tmp_path)[0].handle(
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "cost_overview", "arguments": arguments}}
    )
    assert reply is not None
    assert reply["result"]["isError"] is True


def test_runs_recent_lists_only_the_bundle_jobs_newest_first(tmp_path: Path) -> None:
    (tmp_path / "databricks.yml").write_text("bundle:\n  name: shop\n", encoding="utf-8")
    client = SimpleNamespace(jobs=FakeJobs(
        [job(1, "etl"), job(2, "report"), job(3, "other", bundle="elsewhere")],
        {1: [run(10, 1, 1_000_000, "SUCCESS"), run(11, 1, 3_000_000, "FAILED")],
         2: [run(20, 2, 2_000_000, "SUCCESS")], 3: [run(30, 3, 9_000_000, "SUCCESS")]},
    ))  # fmt: skip
    srv, _ = live(tmp_path, client=client)
    answer = call(srv, "runs_recent")
    assert [r["run_id"] for r in answer["runs"]] == [11, 20, 10]
    assert answer["runs"][0]["duration_seconds"] == 90
    assert answer["runs"][0]["state"] == "failed"
    assert set(answer["runs"][0]) == {"run_id", "job_id", "job", "started", "duration_seconds", "state", "result"}
    assert [r["run_id"] for r in call(srv, "runs_recent", {"state": "failed"})["runs"]] == [11]
    assert [r["run_id"] for r in call(srv, "runs_recent", {"job": "report"})["runs"]] == [20]
    assert call(srv, "runs_recent", {"limit": 1})["count"] == 1


def test_runs_recent_without_a_bundle_is_unknown(tmp_path: Path) -> None:
    answer = call(live(tmp_path)[0], "runs_recent")
    assert answer["state"] == "unknown"
    assert "bundle" in answer["reason"]


def test_runs_recent_bounds_the_limit(tmp_path: Path) -> None:
    (tmp_path / "databricks.yml").write_text("bundle:\n  name: shop\n", encoding="utf-8")
    reply = live(tmp_path)[0].handle(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "runs_recent", "arguments": {"limit": 51}},
        }
    )
    assert reply is not None
    assert reply["result"]["isError"] is True


def test_the_workspace_tools_are_read_only_with_schemas(tmp_path: Path) -> None:
    space = Workspace(lambda: "client", None)
    described = {t.name: t.describe() for t in sustain_tools(SustainTools(tmp_path, space))}
    assert set(described) == {"cost_overview", "runs_recent"}
    for tool in described.values():
        assert tool["annotations"]["readOnlyHint"] is True
        assert tool["inputSchema"]["additionalProperties"] is False
