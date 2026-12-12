"""Sustainment tools: routines, platform records and impact; an absent source answers unknown, never empty."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.mcp.server import Server
from bricksmith.mcp.sustain import offline_sustain_tools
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
