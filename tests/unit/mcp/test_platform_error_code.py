"""A tool failure caused by the Databricks platform carries its stable platform code."""

from __future__ import annotations

from typing import Any

from bricksmith.mcp.server import Server
from bricksmith.mcp.tools import Tool


def _sdk_error(name: str) -> type[Exception]:
    return type(name, (Exception,), {"__module__": "databricks.sdk.errors.platform"})


def _call(handler: Any) -> dict[str, Any]:  # noqa: ANN401 - a tool handler
    server = Server([Tool("t", "fails", {}, handler)])
    reply = server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "t", "arguments": {}}})
    assert reply is not None
    return reply["result"]


def test_a_platform_refusal_carries_its_code() -> None:
    def refused(_: object) -> dict[str, Any]:
        msg = "no grant"
        raise _sdk_error("PermissionDenied")(msg)

    result = _call(refused)
    assert result["isError"] is True
    assert result["structuredContent"] == {
        "error": {"code": "platform_permission_denied", "message": "PermissionDenied: no grant"}
    }
    assert result["content"][0]["text"].startswith("platform_permission_denied: ")


def test_a_plain_bug_keeps_its_text_and_has_no_code() -> None:
    def bug(_: object) -> dict[str, Any]:
        msg = "kaput"
        raise RuntimeError(msg)

    assert _call(bug) == {"content": [{"type": "text", "text": "RuntimeError: kaput"}], "isError": True}
