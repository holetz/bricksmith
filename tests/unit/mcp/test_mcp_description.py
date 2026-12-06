"""The MCP server answers graph, lineage and catalog from a description with no task module present."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from bricksmith.description.export import export_project
from bricksmith.mcp.server import Server, build_parser, build_tools
from bricksmith.mcp.tools import offline_tools
from tests.unit.mcp.test_mcp_server import make_project, request

if TYPE_CHECKING:
    from pathlib import Path

CALLS = (
    ("graph_lookup", {}),
    ("graph_lookup", {"task": "lake.shop.sessions"}),
    ("lineage_lookup", {"table": "lake.shop.sessions"}),
    ("catalog_lookup", {}),
    ("catalog_lookup", {"table": "lake.shop.visits"}),
)


def call(server: Server, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    reply = server.handle(request("tools/call", {"name": name, "arguments": arguments}))
    assert reply is not None
    result = reply["result"]
    assert not result.get("isError"), result
    return json.loads(result["content"][0]["text"])


def test_a_description_answers_like_discovery(tmp_path: Path) -> None:
    root = make_project(tmp_path / "found")
    description = tmp_path / "project.json"
    description.write_text(export_project(root).to_json(), encoding="utf-8")
    bare = tmp_path / "bare"
    (bare / "registry").mkdir(parents=True)
    (bare / "registry" / "columns.toml").write_text(
        (root / "registry" / "columns.toml").read_text(encoding="utf-8"), encoding="utf-8"
    )
    found = Server(offline_tools(root))
    described = Server(offline_tools(bare, description))
    for name, arguments in CALLS:
        expected, actual = call(found, name, arguments), call(described, name, arguments)
        if name == "graph_lookup" and "task" in arguments:
            for key in ("upstream", "downstream"):
                assert actual[key] == expected[key]
            assert actual["task"]["id"] == expected["task"]["id"]
            assert {r["target"] for r in actual["reads"]} == {r["target"] for r in expected["reads"]}
        else:
            assert actual == expected


def test_the_flag_reaches_the_tools(tmp_path: Path) -> None:
    root = make_project(tmp_path / "found")
    description = tmp_path / "project.json"
    description.write_text(export_project(root).to_json(), encoding="utf-8")
    args = build_parser().parse_args(["--project", str(tmp_path / "bare"), "--description", str(description)])
    server = Server(build_tools(args))
    assert [t["id"] for t in call(server, "graph_lookup", {})["tasks"]] == [
        "lake.shop.funnel",
        "lake.shop.sessions",
        "lake.shop.visits",
    ]
