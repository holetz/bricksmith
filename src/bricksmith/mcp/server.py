"""The MCP stdio loop: newline-delimited JSON-RPC 2.0 with ``initialize``, ``ping``, ``tools/list`` and ``tools/call``.

Every reply is one JSON line on stdout; diagnostics go to stderr. ``initialize`` and ``tools/list`` need no workspace,
credential or network, so a harness can register the server offline.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any, TextIO

from bricksmith.errors import BricksmithError
from bricksmith.mcp.tools import ArgumentError, Tool, offline_tools
from bricksmith.platform_errors import translate

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Sequence

    from bricksmith.mcp.usage import UsageLog

#: Protocol revisions this server speaks, newest first; a client asking another one gets the newest.
PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INSTRUCTIONS = (
    "Tools over one bricksmith project: the task graph, table lineage, catalog and stored numbers evidence offline, "
    "and (with a Databricks profile) run diagnosis, table freshness, guarded SELECT queries, table profile and compare "
    "and Genie agents. Table tools read inside the execution slice (--slice). Everything is read-only except "
    "table_export, which only previews unless apply is true and then adds a new volume file, never overwriting."
)


def _version() -> str:
    from importlib.metadata import PackageNotFoundError, version  # noqa: PLC0415 - read once per initialize

    try:
        return version("bricksmith")
    except PackageNotFoundError:  # pragma: no cover - a source tree without an installed distribution
        return "0.0.0"


def _error(request_id: object, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}


def _result(request_id: object, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": request_id, "result": result}


class Server:
    """Answers MCP requests with a fixed set of read-only tools."""

    def __init__(self, tools: Iterable[Tool], usage: UsageLog | None = None) -> None:
        """Index the tools by name; ``usage`` (when given) records every tool call."""
        self.tools = {tool.name: tool for tool in tools}
        self._usage = usage

    def handle_line(self, line: str) -> dict[str, Any] | None:
        """Answer one raw line; ``None`` for a blank line or a notification."""
        if not line.strip():
            return None
        try:
            message = json.loads(line)
        except json.JSONDecodeError as error:
            return _error(None, PARSE_ERROR, f"parse error: {error.msg}")
        return self.handle(message)

    def handle(self, message: object) -> dict[str, Any] | None:
        """Answer one decoded message; ``None`` for a notification."""
        if (
            not isinstance(message, dict)
            or message.get("jsonrpc") != "2.0"
            or not isinstance(message.get("method"), str)
        ):
            request_id = message.get("id") if isinstance(message, dict) else None
            return _error(request_id, INVALID_REQUEST, "invalid request: expected a JSON-RPC 2.0 object with a method")
        if "id" not in message:
            return None  # notifications (initialized, cancelled) need no reply
        request_id = message["id"]
        params = message.get("params") or {}
        if not isinstance(params, dict):
            return _error(request_id, INVALID_PARAMS, "params must be an object")
        method = message["method"]
        answers = {"initialize": self._initialize, "ping": lambda _: {}, "tools/list": self._list}
        if method in answers:
            return _result(request_id, answers[method](params))
        if method == "tools/call":
            return self._call(request_id, params)
        return _error(request_id, METHOD_NOT_FOUND, f"method not found: {method}")

    @staticmethod
    def _initialize(params: dict[str, Any]) -> dict[str, Any]:
        asked = params.get("protocolVersion")
        return {
            "protocolVersion": asked if asked in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0],
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": "bricksmith", "version": _version()},
            "instructions": INSTRUCTIONS,
        }

    def _list(self, _: dict[str, Any]) -> dict[str, Any]:
        return {"tools": [tool.describe() for tool in self.tools.values()]}

    def _call(self, request_id: object, params: dict[str, Any]) -> dict[str, Any]:
        tool = self.tools.get(params.get("name"))  # type: ignore[arg-type]
        if tool is None:
            return _error(request_id, INVALID_PARAMS, f"unknown tool: {params.get('name')}")
        try:
            arguments = tool.check(params.get("arguments"))
        except ArgumentError as error:
            return _error(request_id, INVALID_PARAMS, str(error))
        started = time.monotonic()
        try:
            payload = tool.handler(arguments)
        except Exception as error:  # noqa: BLE001 - a failing tool answers with an error result, the server lives on
            self._record(tool, arguments, started, ok=False)
            platform = None if isinstance(error, BricksmithError) else translate(error)
            if platform is not None:
                return _result(
                    request_id,
                    {
                        "content": [{"type": "text", "text": f"{platform.code}: {platform.message}"}],
                        "structuredContent": {"error": platform.to_dict()},
                        "isError": True,
                    },
                )
            text = error.message if isinstance(error, BricksmithError) else f"{type(error).__name__}: {error}"
            return _result(request_id, {"content": [{"type": "text", "text": text}], "isError": True})
        self._record(tool, arguments, started, ok=True)
        text = json.dumps(payload, sort_keys=True, default=str)
        return _result(request_id, {"content": [{"type": "text", "text": text}], "structuredContent": payload})

    def _record(self, tool: Tool, arguments: dict[str, Any], started: float, *, ok: bool) -> None:
        if self._usage is not None:
            self._usage.record(tool.name, arguments, ok=ok, seconds=time.monotonic() - started)

    def serve(self, stdin: TextIO, stdout: TextIO) -> None:
        """Answer every line of ``stdin`` until it closes."""
        for line in stdin:
            reply = self.handle_line(line)
            if reply is not None:
                stdout.write(json.dumps(reply, default=str) + "\n")
                stdout.flush()


def build_parser() -> argparse.ArgumentParser:
    """Return the ``bricksmith-mcp`` argument parser."""
    parser = argparse.ArgumentParser(prog="bricksmith-mcp", description="Read-only MCP server (stdio) over bricksmith.")
    parser.add_argument("--project", default=".", help="project root holding bricksmith.toml (default: .)")
    parser.add_argument(
        "--description",
        help="project description JSON read instead of discovering task modules (the registry stays from --project)",
    )
    parser.add_argument("--env", help="environment to activate for the workspace tools (default: free)")
    parser.add_argument("--env-file", help="dotenv file to load explicitly")
    parser.add_argument("--profile", help="Databricks profile (overrides the environment's)")
    parser.add_argument("--target", help="bundle target")
    parser.add_argument(
        "--slice",
        help="execution slice of the table tools: values (a,b), a set (@name) or all (default: $BRICKSMITH_SLICE, "
        "else the target's default)",
    )
    parser.add_argument(
        "--evidence-dir", help="directory of stored numbers evidence (<dir>/<contract>/<fingerprint>.json)"
    )
    parser.add_argument("--usage-log", help="append one JSON line per tool call to this file (default: no log)")
    parser.add_argument(
        "--warehouse",
        default=os.environ.get("BRICKSMITH_WAREHOUSE_ID"),
        help="SQL warehouse id for table_freshness and query (default: $BRICKSMITH_WAREHOUSE_ID)",
    )
    parser.add_argument(
        "--genie-caller",
        default="bricksmith-mcp",
        help="caller label the Genie tools send with every request (default: bricksmith-mcp)",
    )
    return parser


def _client(args: argparse.Namespace) -> Callable[[], Any]:
    def build() -> Any:  # noqa: ANN401 - a WorkspaceClient
        from bricksmith.cli.common import context_from_args  # noqa: PLC0415 - resolved on first workspace call
        from bricksmith.clients import Clients  # noqa: PLC0415

        return Clients(context_from_args(args)).workspace()

    return build


def _scope(args: argparse.Namespace) -> Any:  # noqa: ANN401 - a Scope, imported where used
    from bricksmith.mcp.scope import Scope  # noqa: PLC0415 - keeps the module light

    return Scope(args.project, args.slice, environment=args.env or "free", target=args.target)


def build_tools(args: argparse.Namespace) -> list[Tool]:
    """Return the tools this server exposes for the parsed arguments; nothing connects here."""
    from bricksmith.genie.client import CallerIdentity  # noqa: PLC0415 - keeps the module light
    from bricksmith.mcp.data import TableTools, table_tools  # noqa: PLC0415
    from bricksmith.mcp.evidence import evidence_tools  # noqa: PLC0415
    from bricksmith.mcp.genie import GenieTools, genie_tools  # noqa: PLC0415
    from bricksmith.mcp.sustain import SustainTools, offline_sustain_tools, sustain_tools  # noqa: PLC0415
    from bricksmith.mcp.workspace import Workspace, workspace_tools  # noqa: PLC0415

    scope = _scope(args)
    space = Workspace(_client(args), args.warehouse, scope=scope)
    caller = CallerIdentity("agent_tool", args.genie_caller)
    return [
        *offline_tools(args.project, args.description),
        *evidence_tools(None if args.evidence_dir is None else Path(args.project) / args.evidence_dir),
        *workspace_tools(space),
        *table_tools(TableTools(space, scope)),
        *offline_sustain_tools(args.project),
        *sustain_tools(SustainTools(args.project, space)),
        *genie_tools(GenieTools(space, caller)),
    ]


def main(argv: Sequence[str] | None = None) -> int:
    """Run the server on stdin/stdout until the client closes the stream."""
    args = build_parser().parse_args(argv)
    usage = None
    if args.usage_log:
        from bricksmith.mcp.usage import UsageLog  # noqa: PLC0415 - only when a log is asked for

        usage = UsageLog(args.usage_log, label=_scope(args).label)
    Server(build_tools(args), usage).serve(sys.stdin, sys.stdout)
    return 0


if __name__ == "__main__":
    sys.exit(main())
