"""The retired console's cases on the app: routes over the operations, guards, on-behalf-of token, a real socket."""
# ruff: noqa: PT018 - dense assertions

from __future__ import annotations

import argparse
import json
import socket
import threading
import time
import urllib.error
import urllib.request
from importlib.resources import files
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest
import uvicorn
from starlette.testclient import TestClient

from bricksmith.app import cli
from bricksmith.app.access import Access
from bricksmith.app.server import create_app
from bricksmith.cli.main import main
from bricksmith.errors import UsageError
from bricksmith.monitor.stability.ops import Operations

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping

HOST = "localhost:8765"
JSON = {"host": HOST, "content-type": "application/json"}
STATIC = files("bricksmith.app") / "static"


class _Sql:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, object]]] = []

    def run(self, statement: str, params: Any = None) -> list[dict[str, Any]]:  # noqa: ANN401
        self.calls.append((statement, dict(params or {})))
        return [{"dataset": "orders", "status": "red"}] if "FROM" in statement else []


class _Jobs:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def run_now(self, **kwargs: Any) -> SimpleNamespace:  # noqa: ANN401
        self.calls.append(kwargs)
        return SimpleNamespace(run_id=5)


class Console:
    """The console's ``handle(method, path, headers, body)`` over the app, answering ``(status, type, body)``."""

    def __init__(self, ops_for: Any, *, allowed_hosts: tuple[str, ...], **kwargs: Any) -> None:  # noqa: ANN401
        app = create_app(lambda token: {"stability": ops_for(token)}, allowed_hosts=allowed_hosts, **kwargs)
        self.client = TestClient(app, base_url=f"http://{HOST}")

    def handle(self, method: str, path: str, headers: dict[str, str], body: bytes = b"") -> tuple[int, str, bytes]:
        reply = self.client.request(method, path, headers=headers, content=body)
        return reply.status_code, reply.headers.get("content-type", ""), reply.content


def _console(**kwargs: Any) -> tuple[Console, _Sql, _Jobs, list[str | None]]:  # noqa: ANN401
    sql, jobs, tokens = _Sql(), _Jobs(), []

    def ops_for(token: str | None) -> Operations:
        tokens.append(token)
        return Operations(sql, "main.mon", jobs=jobs, now=lambda: "2026-02-01T00:00:00+00:00")

    return Console(ops_for, allowed_hosts=(HOST,), **kwargs), sql, jobs, tokens


def _signed(**kwargs: Any) -> tuple[Console, _Sql, _Jobs, list[str | None]]:  # noqa: ANN401
    """A local console whose writes are signed by the fixed local author (the form's author is never read)."""
    return _console(access=Access(local_author="ana"), **kwargs)


def _body(reply: tuple[int, str, bytes]) -> Any:  # noqa: ANN401
    return json.loads(reply[2])


def test_the_page_and_the_reads() -> None:
    console, sql, _, _ = _console()
    status, kind, page = console.handle("GET", "/", {"host": HOST})
    script = "".join(m.read_text(encoding="utf-8") for m in STATIC.joinpath("js").iterdir() if m.name.endswith(".js"))
    assert status == 200 and kind.startswith("text/html") and page == STATIC.joinpath("index.html").read_bytes()
    assert "dangerouslySetInnerHTML" not in script and "innerHTML" not in script  # never markup from data
    assert _body(console.handle("GET", "/api/stability/status", {"host": HOST}))["status"][0]["dataset"] == "orders"
    assert console.handle("GET", "/api/stability/series?name=orders&metric=psi", {"host": HOST})[0] == 200
    assert sql.calls[-1][1] == {"dataset": "orders", "metric": "psi"}
    for name in ("alerts", "marks", "actions", "runs"):
        assert console.handle("GET", f"/api/stability/{name}?name=orders", {"host": HOST})[0] == 200
    assert console.handle("GET", "/api/stability/nope", {"host": HOST})[0] == 404
    assert console.handle("GET", "/elsewhere", {"host": HOST})[0] == 404


def test_changes_go_through_the_verbs_rows() -> None:
    console, sql, jobs, _ = _signed(job_id="42")
    mark = {"name": "orders", "period": "2025-04", "mark": "excluded", "reason": "migration", "author": "ana"}
    assert _body(console.handle("POST", "/api/stability/mark", JSON, json.dumps(mark).encode()))["mark"]["mark"] == (
        "excluded"
    )
    assert sql.calls[-1][0].startswith("INSERT INTO main.mon.stability_marks")
    undo = {k: v for k, v in mark.items() if k != "mark"}
    assert console.handle("POST", "/api/stability/unmark", JSON, json.dumps(undo).encode())[0] == 200
    assert sql.calls[-1][1]["mark"] == "unmarked"
    act = {"name": "orders", "alert_id": "a1", "action": "analysis", "reason": "looking", "author": "ana"}
    assert console.handle("POST", "/api/stability/action", JSON, json.dumps(act).encode())[0] == 200
    assert sql.calls[-1][0].startswith("INSERT INTO main.mon.stability_actions")
    assert console.handle("POST", "/api/stability/reprocess", JSON, b'{"periods": "2026-01..2026-02"}')[0] == 200
    assert jobs.calls == [{"job_id": 42, "job_parameters": {"reprocess": "2026-01..2026-02"}}]


def test_the_author_defaults_to_the_forwarded_user_and_refusals_are_400() -> None:
    console, sql, _, _ = _console()
    body = json.dumps({"name": "orders", "period": "2025-04", "mark": "accepted", "reason": "ok"}).encode()
    assert (
        console.handle("POST", "/api/stability/mark", {**JSON, "X-Forwarded-Email": "bo@example.com"}, body)[0] == 200
    )
    assert sql.calls[-1][1]["author"] == "bo@example.com"
    refused = console.handle("POST", "/api/stability/mark", JSON, body)  # no author at all
    assert refused[0] == 400 and "author" in _body(refused)["error"]
    assert console.handle("POST", "/api/stability/reprocess", JSON, b'{"periods": "2026-01"}')[0] == 400  # no job
    assert (
        "missing: period"
        in _body(console.handle("POST", "/api/stability/mark", JSON, b'{"name": "o", "mark": "x"}'))["error"]
    )
    assert console.handle("POST", "/api/stability/mark", JSON, b"[1]")[0] == 400
    assert console.handle("POST", "/api/stability/mark", JSON, b"{")[0] == 400
    assert console.handle("POST", "/api/stability/mark", JSON, b" " * 70000)[0] == 413


def test_guards_refuse_foreign_hosts_origins_and_form_posts() -> None:
    console, sql, _, _ = _console()
    assert console.handle("GET", "/api/stability/status", {"host": "evil.example:8765"})[0] == 403
    assert console.handle("GET", "/api/stability/status", {"host": ""})[0] == 403
    body = b'{"name": "orders"}'
    assert console.handle("POST", "/api/stability/mark", {"host": HOST, "content-type": "text/plain"}, body)[0] == 415
    form = {"host": HOST, "content-type": "application/x-www-form-urlencoded"}
    assert console.handle("POST", "/api/stability/mark", form, body)[0] == 415
    assert console.handle("POST", "/api/stability/mark", {**JSON, "Origin": "http://evil.example"}, body)[0] == 403
    assert (
        console.handle("POST", "/api/stability/mark", {**JSON, "Origin": f"http://{HOST}"}, body)[0] == 400
    )  # past the guard, short of fields
    assert console.handle("DELETE", "/api/stability/mark", JSON)[0] == 405
    assert sql.calls == []


def test_an_unexpected_failure_shows_nothing_and_on_behalf_of_needs_the_user_token() -> None:
    def boom(_: str | None) -> Operations:
        msg = "secret detail"
        raise RuntimeError(msg)

    broken = Console(boom, allowed_hosts=(HOST,))
    reply = broken.handle("GET", "/api/stability/status", {"host": HOST})
    assert reply[0] == 500 and b"secret" not in reply[2]
    console, _, _, tokens = _console(on_behalf_of=True)
    assert console.handle("GET", "/api/stability/status", {"host": HOST})[0] == 401 and tokens == []
    assert console.handle("GET", "/api/stability/status", {"host": HOST, "X-Forwarded-Access-Token": "tok"})[0] == 200
    assert tokens == ["tok"]
    local, _, _, local_tokens = _console()
    local.handle("GET", "/api/stability/status", {"host": HOST, "x-forwarded-access-token": "ignored"})
    assert local_tokens == [None]  # a token is used only when the app runs on behalf of the user


def _args(**overrides: Any) -> argparse.Namespace:  # noqa: ANN401
    values = {
        "warehouse": "wh", "scope": "main.mon", "monitor": None, "stability_prefix": "stability_",
        "model_prefix": "model_monitoring_", "job": "7", "host": "127.0.0.1", "port": 0, "on_behalf_of": False,
        "allow_host": [], "author": None, "role_group": [], "ignore_days": 7, "ignore_max_days": 90,
        "env_file": None, "env": None, "profile": None, "target": None, "json": False,
    }  # fmt: skip
    return argparse.Namespace(**{**values, **overrides})


@pytest.fixture
def stability_console_served(monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[str, _Sql]]:
    sql, jobs = _Sql(), _Jobs()
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    monitors: Mapping[str, Operations] = {"stability": Operations(sql, "main.mon", jobs=jobs)}
    monkeypatch.setattr(cli, "monitors_for", lambda _a: lambda _t: monitors)
    app, _, _ = cli.build_app(_args(port=port, no_cache=True))
    server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.02)
    yield f"http://127.0.0.1:{port}", sql
    server.should_exit = True
    thread.join(timeout=10)
    sock.close()


def test_a_real_request_round_trip(stability_console_served: tuple[str, _Sql]) -> None:
    url, sql = stability_console_served
    with urllib.request.urlopen(f"{url}/api/stability/status", timeout=5) as response:  # noqa: S310 - localhost
        assert response.status == 200 and response.headers["Cache-Control"] == "no-store"
        assert json.loads(response.read())["status"][0]["dataset"] == "orders"
    # No body: the server refuses before reading one, and on Windows the unread bytes reset the connection.
    request = urllib.request.Request(  # noqa: S310
        f"{url}/api/stability/mark", data=b"", headers={"Content-Type": "text/plain"}, method="POST"
    )
    with pytest.raises(urllib.error.HTTPError) as refused:
        urllib.request.urlopen(request, timeout=5)  # noqa: S310
    assert refused.value.code == 415 and len(sql.calls) == 1


def test_the_command_builds_a_local_server_and_refuses_what_it_cannot_serve(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli, "monitors_for", lambda _a: lambda _t: {})
    _, host, port = cli.build_app(_args(port=0))
    assert (host, port) == ("127.0.0.1", 0)
    with pytest.raises(UsageError, match="--warehouse"):
        cli.build_app(_args(warehouse=""))
    with pytest.raises(UsageError, match="--allow-host"):
        cli.build_app(_args(on_behalf_of=True))
    assert main(["app"]) == 2  # the verb is registered and refuses without a warehouse
