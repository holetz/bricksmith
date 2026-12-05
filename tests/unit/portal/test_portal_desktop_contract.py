"""The desktop shell's child contract: ``desktop/contract.json`` against the real ``bricksmith portal serve``.

The Rust shell compiles the same file in (``include_str!``), so a drift on either side fails one of the two suites.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import urllib.request
from pathlib import Path
from typing import Any

import pytest

from bricksmith.portal.panel import STATES
from bricksmith.portal.session import TOKEN_ENV

CONTRACT = json.loads((Path(__file__).resolve().parents[3] / "desktop" / "contract.json").read_text(encoding="utf-8"))
ENTRY = "import sys; from bricksmith.cli.main import main; sys.exit(main(sys.argv[1:]))"
TOKEN = "d" * 64


def _first_line(process: subprocess.Popen[str], seconds: float = 30.0) -> str:
    found: list[str] = []
    reader = threading.Thread(target=lambda: found.append(process.stdout.readline() if process.stdout else ""))
    reader.start()
    reader.join(seconds)
    assert found, "the portal printed no handshake line in time"
    return found[0]


def _get_json(url: str) -> Any:  # noqa: ANN401 - the API's JSON
    request = urllib.request.Request(url, headers={"authorization": f"Bearer {TOKEN}"})  # noqa: S310 - loopback
    with urllib.request.urlopen(request, timeout=10) as answer:  # noqa: S310
        assert answer.status == 200
        return json.loads(answer.read().decode())


def test_the_contract_names_the_portal_token_and_states() -> None:
    assert CONTRACT["tokenEnv"] == TOKEN_ENV
    assert CONTRACT["states"] == list(STATES)
    assert CONTRACT["launcher"] == "bricksmith"
    assert CONTRACT["serveArgs"][:3] == ["portal", "serve", "--json"]


@pytest.fixture
def child(tmp_path: Path) -> Any:  # noqa: ANN401 - yields the handshake and the process
    """The real portal, started exactly as the shell starts it: contract arguments, project flag and token."""
    command = [sys.executable, "-c", ENTRY, *CONTRACT["serveArgs"], CONTRACT["projectFlag"], str(tmp_path)]
    env = {**os.environ, CONTRACT["tokenEnv"]: TOKEN}
    process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
    try:
        yield _first_line(process), process
    finally:
        process.terminate()
        process.wait(timeout=15)


def test_the_shell_parses_the_handshake_and_reads_the_summary_and_inbox(child: Any) -> None:  # noqa: ANN401
    line, process = child
    assert line.endswith("\n")
    assert line.count("\n") == 1
    handshake = json.loads(line)
    # What service.rs reads: ok true, a url and an integer port; pid is informational.
    assert handshake["ok"] is True
    assert isinstance(handshake["port"], int)
    assert 0 < handshake["port"] < 65536
    assert handshake["pid"] == process.pid
    base = f"http://127.0.0.1:{handshake['port']}"
    assert handshake["url"].startswith(f"{base}/auth?nonce=")

    summary = _get_json(base + CONTRACT["summaryPath"])
    # What state.rs reads: the aggregate state, the waiting count and each panel's id, title and state.
    assert summary["state"] in CONTRACT["states"]
    assert isinstance(summary["waiting"], int)
    # What alerts.rs gates desktop notifications on: the effective [portal] notifications setting.
    assert isinstance(summary["notifications"], bool)
    assert summary["panels"]
    for row in summary["panels"]:
        assert isinstance(row["id"], str)
        assert isinstance(row["title"], str)
        assert row["state"] in CONTRACT["states"]
        assert isinstance(row["waiting"], int)

    inbox = _get_json(base + CONTRACT["inboxPath"])
    # What alerts.rs reads: a list of items, each with a panel, an id, a title and a state.
    assert isinstance(inbox["items"], list)
    for item in inbox["items"]:
        assert {"panel", "id", "title", "state"} <= item.keys()


def test_a_refusal_is_one_line_the_shell_reads_as_failed(tmp_path: Path) -> None:
    command = [sys.executable, "-c", ENTRY, *CONTRACT["serveArgs"], CONTRACT["projectFlag"], str(tmp_path / "gone")]
    done = subprocess.run(command, capture_output=True, text=True, timeout=60, check=False)
    assert done.returncode != 0
    lines = done.stdout.splitlines()
    assert len(lines) == 1
    refusal = json.loads(lines[0])
    assert refusal["ok"] is False
    assert isinstance(refusal["code"], str)
    assert isinstance(refusal["message"], str)
