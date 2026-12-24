"""``bricksmith portal``: the one-line handshake a desktop parent reads, its failures, and the panels verb."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.cli.main import main
from bricksmith.portal.session import TOKEN_ENV

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

ENTRY = "import sys; from bricksmith.cli.main import main; sys.exit(main(sys.argv[1:]))"
TOKEN = "p" * 40


def _first_line(process: subprocess.Popen[str], seconds: float = 30.0) -> str:
    """Return the child's first stdout line, or fail when it prints none in time."""
    found: list[str] = []
    reader = threading.Thread(target=lambda: found.append(process.stdout.readline() if process.stdout else ""))
    reader.start()
    reader.join(seconds)
    assert found, "the portal printed no handshake line in time"
    return found[0]


@pytest.fixture
def portal_cli_portal(tmp_path: Path) -> Iterator[tuple[dict[str, Any], subprocess.Popen[str]]]:
    """A real ``bricksmith portal serve --json --port 0`` child, with the parent's token, stopped after the test."""
    (tmp_path / "bricksmith.toml").write_text("[portal]\nrefresh_seconds = 15\n", encoding="utf-8")
    env = {**os.environ, TOKEN_ENV: TOKEN}
    command = [sys.executable, "-c", ENTRY, "portal", "serve", "--project", str(tmp_path), "--json", "--port", "0"]
    process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
    try:
        yield json.loads(_first_line(process)), process
    finally:
        process.terminate()
        process.wait(timeout=15)


def _get(url: str, headers: dict[str, str] | None = None) -> tuple[int, dict[str, str], str]:
    request = urllib.request.Request(url, headers=headers or {})  # noqa: S310 - a loopback URL the test built
    try:
        with urllib.request.urlopen(request, timeout=10) as answer:  # noqa: S310
            return answer.status, dict(answer.headers), answer.read().decode()
    except urllib.error.HTTPError as error:
        return error.code, dict(error.headers), error.read().decode()


def test_serve_prints_one_handshake_line_and_the_link_works_once(
    portal_cli_portal: tuple[dict[str, Any], subprocess.Popen[str]],
) -> None:
    line, process = portal_cli_portal
    assert set(line) == {"ok", "url", "port", "pid"}
    assert line["ok"] is True
    assert line["pid"] == process.pid
    assert line["url"].startswith(f"http://127.0.0.1:{line['port']}/auth?nonce=")
    status, headers, body = _get(line["url"])
    assert status == 200
    assert "HttpOnly" in headers["set-cookie"]
    assert "SameSite=Strict" in headers["set-cookie"]
    assert 'http-equiv="refresh"' in body
    assert _get(line["url"])[0] == 401
    base = f"http://127.0.0.1:{line['port']}"
    assert _get(f"{base}/api/summary")[0] == 401
    status, _headers, body = _get(f"{base}/api/summary", {"authorization": f"Bearer {TOKEN}"})
    assert status == 200
    ids = [p["id"] for p in json.loads(body)["panels"]]
    assert ids[0] == "home"
    assert "about" in ids
    assert json.loads(_get(f"{base}/api/panels", {"authorization": f"Bearer {TOKEN}"})[2])["refresh_seconds"] == 15


def test_a_taken_port_is_reported_on_the_handshake_line(tmp_path: Path) -> None:
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen(1)
        port = taken.getsockname()[1]
        command = [sys.executable, "-c", ENTRY, "portal", "serve", "--project", str(tmp_path), "--json"]
        done = subprocess.run([*command, "--port", str(port)], capture_output=True, text=True, timeout=60, check=False)
    assert done.returncode != 0
    lines = done.stdout.splitlines()
    assert len(lines) == 1
    line = json.loads(lines[0])
    assert line["ok"] is False
    assert line["code"] == "port-in-use"
    assert str(port) in line["message"]


@pytest.mark.parametrize(
    ("argv", "code"),
    [
        (["--host", "0.0.0.0"], "not-loopback"),  # noqa: S104 - the refused address
        (["--role-group", "viewer=x"], "usage"),
        (["--on-behalf-of"], "usage"),
    ],
)
def test_start_failures_are_one_json_line_on_stdout(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], argv: list[str], code: str
) -> None:
    assert main(["portal", "serve", "--project", str(tmp_path), "--json", *argv]) != 0
    out = capsys.readouterr().out.splitlines()
    assert len(out) == 1
    assert json.loads(out[0])["code"] == code


def test_a_bad_table_or_token_is_a_config_failure(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "bricksmith.toml").write_text('[portal]\nprofile = "DEFAULT"\n', encoding="utf-8")
    assert main(["portal", "serve", "--project", str(tmp_path), "--json"]) == 3
    assert json.loads(capsys.readouterr().out)["code"] == "config"
    (tmp_path / "bricksmith.toml").write_text("", encoding="utf-8")
    monkeypatch.setenv(TOKEN_ENV, "short")
    assert main(["portal", "serve", "--project", str(tmp_path), "--json"]) == 3
    assert "at least 32" in json.loads(capsys.readouterr().out)["message"]
    assert main(["portal", "serve", "--project", str(tmp_path / "missing"), "--json"]) == 2
    assert json.loads(capsys.readouterr().out)["code"] == "usage"


def test_without_json_a_failure_is_the_cli_error(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["portal", "serve", "--project", str(tmp_path), "--host", "10.0.0.1"]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "loopback only" in captured.err


def test_panels_prints_every_summary_without_a_server(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["portal", "panels", "--project", str(tmp_path), "--panel", "about", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert {p["id"]: p["state"] for p in payload["panels"]}["about"] == "ok"
    assert main(["portal", "panels", "--project", str(tmp_path), "--panel", "about", "--json"]) == 0
    assert [p["id"] for p in json.loads(capsys.readouterr().out)["panels"]] == ["about"]
    assert main(["portal", "panels", "--project", str(tmp_path), "--panel", "quality"]) == 0
    assert "  not set up quality " in capsys.readouterr().out
    assert main(["portal", "panels", "--project", str(tmp_path), "--panel", "nothing"]) == 0
    assert capsys.readouterr().out.startswith(f"nothing is set up · 0 waiting · {tmp_path.name}")
