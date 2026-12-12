"""Load test: after ``agents install --apply``, each harness lists the shipped skills and the server's tools.

Offline: the harness-side discovery reads each harness's own skills directory and MCP file; the registered
command line is parsed by ``bricksmith-mcp``'s own parser and its tool list built, connecting nothing. A live
listing inside each harness binary is not proved here.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from bricksmith.agentpack import HARNESSES, discover, shipped_pack
from bricksmith.cli.main import main
from bricksmith.mcp.server import build_parser, build_tools

if TYPE_CHECKING:
    from pathlib import Path

SKILLS = (
    "bricksmith-deploy-review",
    "bricksmith-diagnose",
    "bricksmith-panel-check",
    "bricksmith-registry",
    "bricksmith-run",
)
OFFLINE_TOOLS = {"graph_lookup", "lineage_lookup", "catalog_lookup"}


@pytest.mark.parametrize("harness", sorted(HARNESSES))
def test_harness_lists_the_skills_and_the_server_tools(
    harness: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = main(["agents", "install", "--project", str(tmp_path), "--harness", harness, "--apply", "--json"])
    capsys.readouterr()
    assert code == 0
    found = discover(tmp_path, harness)
    assert set(found.skills) >= set(SKILLS)
    assert {p.parent.name for p in shipped_pack().glob("*/SKILL.md")} == set(found.skills)
    assert list(found.servers) == ["bricksmith"]
    command, *args = found.servers["bricksmith"]
    assert command == "bricksmith-mcp"
    parsed = build_parser().parse_args(args)
    names = {tool.name for tool in build_tools(parsed)}
    assert names >= OFFLINE_TOOLS
    other = discover(tmp_path, next(name for name in HARNESSES if name != harness))
    assert other.skills == ()
    assert other.servers == {}
