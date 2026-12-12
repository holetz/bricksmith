"""MCP server: JSON-RPC handling, the tool registry and the offline graph, lineage and catalog tools."""

from __future__ import annotations

import json
import textwrap
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.errors import ValidationError
from bricksmith.mcp.server import (
    INVALID_PARAMS,
    INVALID_REQUEST,
    METHOD_NOT_FOUND,
    PARSE_ERROR,
    PROTOCOL_VERSIONS,
    Server,
    build_parser,
    build_tools,
)
from bricksmith.mcp.tools import Tool, offline_tools

if TYPE_CHECKING:
    from pathlib import Path

TASKS = {
    "catalogs/lake/shop/visits.py": """
        from bricksmith.tasks import Task

        class Visits(Task):
            def run(self, ctx):
                return None
    """,
    "catalogs/lake/shop/sessions.py": """
        from bricksmith.tasks import Task

        class Sessions(Task):
            def run(self, ctx):
                return ctx.read("visits")
    """,
    "catalogs/lake/shop/funnel.py": """
        from bricksmith.tasks import Task

        class Funnel(Task):
            def run(self, ctx):
                return ctx.read("sessions")
    """,
}

PROJECT_TOML = """
[mappings.catalogs]
lake = "dev_lake"
"""

REGISTRY_TOML = """
version = 1

[[columns]]
name = "visit_id"
type = "bigint"
description = "Visit key"
sensitivity = "public"

[tables."lake.shop.visits"]
description = "One row per visit"
grain = ["visit_id"]

[tables."lake.shop.visits".columns.visit_id]
"""


def make_project(root: Path, *, registry: bool = True) -> Path:
    for relative, text in TASKS.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(text), encoding="utf-8")
    (root / "bricksmith.toml").write_text(PROJECT_TOML, encoding="utf-8")
    if registry:
        (root / "registry").mkdir()
        (root / "registry" / "columns.toml").write_text(REGISTRY_TOML, encoding="utf-8")
    return root


def request(method: str, params: dict[str, Any] | None = None, request_id: int = 1) -> dict[str, Any]:
    message: dict[str, Any] = {"jsonrpc": "2.0", "id": request_id, "method": method}
    if params is not None:
        message["params"] = params
    return message


def call(server: Server, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
    reply = server.handle(request("tools/call", {"name": name, "arguments": arguments or {}}))
    assert reply is not None
    return reply


def structured(reply: dict[str, Any]) -> dict[str, Any]:
    result = reply["result"]
    assert not result.get("isError"), result
    assert json.loads(result["content"][0]["text"]) == result["structuredContent"]
    return result["structuredContent"]


@pytest.fixture
def server(tmp_path: Path) -> Server:
    return Server(offline_tools(make_project(tmp_path)))


def test_initialize_negotiates_the_protocol_version(server: Server) -> None:
    reply = server.handle(request("initialize", {"protocolVersion": "2025-03-26", "capabilities": {}}))
    assert reply is not None
    result = reply["result"]
    assert result["protocolVersion"] == "2025-03-26"
    assert result["capabilities"] == {"tools": {"listChanged": False}}
    assert result["serverInfo"]["name"] == "bricksmith"
    assert "table_export" in result["instructions"]
    assert "never overwriting" in result["instructions"]
    other = server.handle(request("initialize", {"protocolVersion": "1999-01-01"}))
    assert other is not None
    assert other["result"]["protocolVersion"] == PROTOCOL_VERSIONS[0]


def test_notifications_get_no_reply_and_ping_answers(server: Server) -> None:
    assert server.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    assert server.handle_line("   \n") is None
    assert server.handle(request("ping")) == {"jsonrpc": "2.0", "id": 1, "result": {}}


def test_tools_list_describes_read_only_tools(server: Server) -> None:
    reply = server.handle(request("tools/list"))
    assert reply is not None
    tools = {t["name"]: t for t in reply["result"]["tools"]}
    assert set(tools) == {"graph_lookup", "lineage_lookup", "catalog_lookup"}
    for tool in tools.values():
        assert tool["annotations"]["readOnlyHint"] is True
        assert tool["inputSchema"]["type"] == "object"
        assert tool["inputSchema"]["additionalProperties"] is False
    assert tools["lineage_lookup"]["inputSchema"]["required"] == ["table"]


def test_protocol_errors(server: Server) -> None:
    assert server.handle_line("{not json")["error"]["code"] == PARSE_ERROR  # type: ignore[index]
    assert server.handle([request("ping")])["error"]["code"] == INVALID_REQUEST  # type: ignore[index]
    assert server.handle({"id": 3, "method": "ping"})["error"]["code"] == INVALID_REQUEST  # type: ignore[index]
    assert server.handle(request("resources/list"))["error"]["code"] == METHOD_NOT_FOUND  # type: ignore[index]
    bad_params = {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": [1]}
    assert server.handle(bad_params)["error"]["code"] == INVALID_PARAMS  # type: ignore[index]
    assert call(server, "nope")["error"]["code"] == INVALID_PARAMS
    assert call(server, "lineage_lookup")["error"]["message"] == "lineage_lookup: missing argument(s) table"
    assert call(server, "lineage_lookup", {"table": 3})["error"]["code"] == INVALID_PARAMS
    assert call(server, "graph_lookup", {"bogus": "x"})["error"]["code"] == INVALID_PARAMS


def test_a_failing_tool_is_an_error_result_not_a_crash() -> None:
    def boom(_: object) -> dict[str, Any]:
        msg = "kaput"
        raise RuntimeError(msg)

    def refuse(_: object) -> dict[str, Any]:
        msg = "refused here"
        raise ValidationError(msg)

    server = Server([Tool("boom", "fails", {}, boom), Tool("refuse", "refuses", {}, refuse)])
    assert call(server, "boom")["result"] == {"content": [{"type": "text", "text": "RuntimeError: kaput"}],
                                              "isError": True}  # fmt: skip
    assert call(server, "refuse")["result"]["content"][0]["text"] == "refused here"


def test_graph_lookup_lists_and_resolves_a_task(server: Server) -> None:
    listing = structured(call(server, "graph_lookup"))
    assert [t["id"] for t in listing["tasks"]] == ["lake.shop.funnel", "lake.shop.sessions", "lake.shop.visits"]
    assert listing["order"] == ["lake.shop.visits", "lake.shop.sessions", "lake.shop.funnel"]
    one = structured(call(server, "graph_lookup", {"task": "lake.shop.sessions"}))
    assert one["task"]["id"] == "lake.shop.sessions"
    assert one["upstream"] == ["lake.shop.visits"]
    assert one["downstream"] == ["lake.shop.funnel"]
    assert [r["target"] for r in one["reads"]] == ["lake.shop.visits"]
    missing = call(server, "graph_lookup", {"task": "lake.shop.ghost"})["result"]
    assert missing["isError"] is True
    assert "lake.shop.ghost" in missing["content"][0]["text"]


def test_lineage_lookup_by_logical_and_physical_name(server: Server) -> None:
    logical = structured(call(server, "lineage_lookup", {"table": "lake.shop.sessions"}))
    assert logical == {
        "table": "lake.shop.sessions",
        "physical": "dev_lake.shop.sessions",
        "producers": ["lake.shop.sessions"],
        "consumers": ["lake.shop.funnel"],
        "upstream_tables": ["lake.shop.visits"],
        "downstream_tables": ["lake.shop.funnel"],
    }
    assert structured(call(server, "lineage_lookup", {"table": "DEV_LAKE.shop.sessions"})) == logical
    assert call(server, "lineage_lookup", {"table": "lake.shop.nothing"})["result"]["isError"] is True


def test_catalog_lookup_reads_the_project_registry(server: Server) -> None:
    listing = structured(call(server, "catalog_lookup"))
    assert listing["registry_loaded"] is True
    assert {t["name"]: t["status"] for t in listing["tables"]}["lake.shop.visits"] == "documented"
    visits = structured(call(server, "catalog_lookup", {"table": "dev_lake.shop.visits"}))
    assert visits["name"] == "lake.shop.visits"
    assert visits["grain"] == ["visit_id"]
    assert visits["columns"] == [
        {"name": "visit_id", "type": "bigint", "description": "Visit key", "sensitivity": "public"}
    ]


def test_catalog_lookup_takes_an_explicit_registry(tmp_path: Path) -> None:
    root = make_project(tmp_path, registry=False)
    server = Server(offline_tools(root))
    assert structured(call(server, "catalog_lookup"))["registry_loaded"] is False
    (root / "docs.toml").write_text(REGISTRY_TOML, encoding="utf-8")
    entry = structured(call(server, "catalog_lookup", {"table": "lake.shop.visits", "registry": "docs.toml"}))
    assert entry["registry_loaded"] is True


def test_a_directory_without_a_project_file_is_refused(tmp_path: Path) -> None:
    server = Server(offline_tools(tmp_path))
    result = call(server, "graph_lookup")["result"]
    assert result["isError"] is True
    assert "bricksmith.toml" in result["content"][0]["text"]


def test_parser_defaults_to_the_current_directory() -> None:
    args = build_parser().parse_args([])
    assert args.project == "."
    assert {t.name for t in build_tools(args)} >= {"graph_lookup", "lineage_lookup", "catalog_lookup"}


def test_the_server_registers_the_sustainment_tools_as_read_only() -> None:
    tools = {t.name: t for t in build_tools(build_parser().parse_args([]))}
    assert {"routine_status", "platform_search"} <= set(tools)
    assert all(tools[name].describe()["annotations"]["readOnlyHint"] for name in ("routine_status", "platform_search"))


def test_the_new_options_reach_the_tools_and_the_usage_log(tmp_path: Path) -> None:
    from bricksmith.mcp.usage import UsageLog  # noqa: PLC0415

    args = build_parser().parse_args(["--project", str(tmp_path), "--slice", "all", "--evidence-dir", "ev"])
    assert (args.slice, args.evidence_dir, args.usage_log) == ("all", "ev", None)
    (tmp_path / "ev" / "sales").mkdir(parents=True)
    log = tmp_path / "usage.jsonl"
    server = Server(build_tools(args), UsageLog(log))
    assert structured(call(server, "evidence_lookup")) == {"contracts": []}
    assert call(server, "graph_lookup")["result"]["isError"] is True
    lines = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    assert [(x["tool"], x["ok"]) for x in lines] == [("evidence_lookup", True), ("graph_lookup", False)]
    assert lines[0]["arguments"] == []
