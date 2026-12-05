"""The loopback AI proxy against a fake upstream on another loopback port: no network beyond 127.0.0.1."""

from __future__ import annotations

import http.client
import json
import socketserver
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import TYPE_CHECKING, ClassVar

import pytest

from bricksmith.ai import databricks
from bricksmith.ai.proxy import make_proxy, proxy_url
from bricksmith.cli.main import main
from bricksmith.errors import EXIT_CONFIG, EXIT_OK, ConfigError

if TYPE_CHECKING:
    from collections.abc import Iterator


class Upstream(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    seen: ClassVar[list[dict[str, str]]] = []
    paths: ClassVar[list[str]] = []
    bodies: ClassVar[list[bytes]] = []
    release: ClassVar[threading.Event] = threading.Event()

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        pass

    def do_POST(self) -> None:
        type(self).seen.append({k.lower(): v for k, v in self.headers.items()})
        type(self).paths.append(self.path)
        type(self).bodies.append(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path.endswith("/fail"):
            body = b'{"error": {"code": "bad"}}'
            self.send_response(400)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()  # no length: close-delimited, like a live SSE stream
        self.wfile.write(b'data: {"choices": [{"delta": {"content": "first"}}]}\n\n')
        self.wfile.flush()
        type(self).release.wait(timeout=10)
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()
        self.close_connection = True


@pytest.fixture
def upstream() -> Iterator[str]:
    Upstream.seen.clear()
    Upstream.paths.clear()
    Upstream.bodies.clear()
    Upstream.release = threading.Event()
    server = ThreadingHTTPServer(("127.0.0.1", 0), Upstream)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}/serving-endpoints"
    Upstream.release.set()
    server.shutdown()
    server.server_close()


@pytest.fixture
def proxy(upstream: str) -> Iterator[tuple[str, int]]:
    tokens = iter(range(1, 100))
    server = make_proxy(upstream, lambda: {"Authorization": f"Bearer fresh-{next(tokens)}"})
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield proxy_url(server), server.server_address[1]
    server.shutdown()
    server.server_close()


def _post(port: int, path: str, body: dict[str, object]) -> http.client.HTTPResponse:
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    connection.request(
        "POST",
        path,
        body=json.dumps(body),
        headers={"Authorization": "Bearer client-key", "x-api-key": "client-key", "Content-Type": "application/json"},
    )
    return connection.getresponse()


def test_injects_fresh_token_and_relays_the_stream_as_it_arrives(proxy: tuple[str, int]) -> None:
    url, port = proxy
    assert url == f"http://127.0.0.1:{port}/v1"
    response = _post(port, "/v1/chat/completions", {"model": "route", "stream": True})
    assert response.status == 200
    assert response.getheader("Content-Type") == "text/event-stream"
    first = response.readline()
    assert b"first" in first  # arrived before the upstream finished
    Upstream.release.set()
    rest = response.read()
    assert b"[DONE]" in rest

    _post(port, "/v1/chat/completions", {"model": "route"}).read()
    assert [h["authorization"] for h in Upstream.seen] == ["Bearer fresh-1", "Bearer fresh-2"]
    assert all("x-api-key" not in h for h in Upstream.seen)
    assert Upstream.paths == ["/serving-endpoints/chat/completions"] * 2
    assert json.loads(Upstream.bodies[0]) == {"model": "route", "stream": True}


def test_upstream_errors_pass_through(proxy: tuple[str, int]) -> None:
    response = _post(proxy[1], "/v1/fail", {})
    assert response.status == 400
    assert json.loads(response.read())["error"]["code"] == "bad"


def test_paths_outside_v1_are_not_proxied(proxy: tuple[str, int]) -> None:
    response = _post(proxy[1], "/admin", {})
    assert response.status == 404
    response.read()
    assert Upstream.seen == []


def test_credential_failure_is_a_gateway_error(upstream: str) -> None:
    def broken() -> dict[str, str]:
        msg = "profile has no token"
        raise ConfigError(msg)

    server = make_proxy(upstream, broken)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        response = _post(server.server_address[1], "/v1/chat/completions", {})
        assert response.status == 502
        assert json.loads(response.read())["error"]["code"] == "auth"
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize("host", ["0.0.0.0", "192.0.2.10", "example.test"])  # noqa: S104 - the refusal is the point
def test_non_loopback_bind_is_refused(host: str) -> None:
    with pytest.raises(ConfigError, match="loopback"):
        make_proxy("http://127.0.0.1:1", dict, host=host)


class FakeConfig:
    def __init__(self, profile: str) -> None:
        self.host = f"https://{profile}.example.test"

    def authenticate(self) -> dict[str, str]:
        return {"Authorization": "Bearer t"}


def test_cli_prints_the_handshake_and_serves(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(databricks, "sdk_config", FakeConfig)

    def stop(*_: object, **__: object) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(socketserver.BaseServer, "serve_forever", stop)
    assert main(["ai", "proxy", "--profile", "dev", "--port", "0"]) == EXIT_OK
    handshake = json.loads(capsys.readouterr().out)
    assert handshake["ok"] is True
    assert handshake["url"] == f"http://127.0.0.1:{handshake['port']}/v1"
    assert isinstance(handshake["pid"], int)


def test_cli_without_profile_answers_a_failed_handshake(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["ai", "proxy", "--port", "0"]) == EXIT_CONFIG
    handshake = json.loads(capsys.readouterr().out)
    assert handshake["ok"] is False
    assert handshake["code"] == "config_error"


def test_cli_refuses_a_public_host(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(databricks, "sdk_config", FakeConfig)
    assert main(["ai", "proxy", "--profile", "dev", "--host", "0.0.0.0"]) == EXIT_CONFIG  # noqa: S104
    assert "loopback" in json.loads(capsys.readouterr().out)["message"]
