"""Stdio smoke: the server runs as a subprocess with no Databricks environment and answers a short session."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path


def test_initialize_list_and_call_over_stdio(tmp_path: Path) -> None:
    task = tmp_path / "catalogs" / "lake" / "shop" / "visits.py"
    task.parent.mkdir(parents=True)
    task.write_text(
        textwrap.dedent("""
            from bricksmith.tasks import Task

            class Visits(Task):
                def run(self, ctx):
                    return None
        """),
        encoding="utf-8",
    )
    (tmp_path / "bricksmith.toml").write_text("", encoding="utf-8")
    messages = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize",
         "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "graph_lookup", "arguments": {}}},
    ]  # fmt: skip
    env = {k: v for k, v in os.environ.items() if not k.startswith(("DATABRICKS_", "BRICKSMITH_"))}
    done = subprocess.run(
        [sys.executable, "-m", "bricksmith.mcp.server", "--project", str(tmp_path)],
        input="".join(json.dumps(m) + "\n" for m in messages),
        capture_output=True,
        text=True,
        timeout=60,
        env=env,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    replies = [json.loads(line) for line in done.stdout.splitlines()]
    assert [r["id"] for r in replies] == [1, 2, 3]
    assert replies[0]["result"]["protocolVersion"] == "2025-06-18"
    assert "graph_lookup" in {t["name"] for t in replies[1]["result"]["tools"]}
    assert [t["id"] for t in replies[2]["result"]["structuredContent"]["tasks"]] == ["lake.shop.visits"]


def test_the_root_import_does_not_load_the_server() -> None:
    code = "import sys, bricksmith; print('bricksmith.mcp' in sys.modules)"
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60, check=True)
    assert done.stdout.strip() == "False"
