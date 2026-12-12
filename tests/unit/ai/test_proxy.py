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


def _status(connection: http.client.HTTPConnection) -> int:
    response = connection.getresponse()
    response.read()
    return response.status


def _raw(
    port: int, path: str, headers: dict[str, str], *, method: str = "POST", skip_host: bool = False
) -> tuple[int, dict[str, object]]:
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    connection.putrequest(method, path, skip_host="Host" in headers or skip_host)
    for key, value in headers.items():
        connection.putheader(key, value)
    body = b"{}" if method == "POST" else b""
    connection.putheader("Content-Length", str(len(body)))
    connection.endheaders(body)
    response = connection.getresponse()
    return response.status, json.loads(response.read())


def test_the_reproduction_never_reaches_the_upstream(upstream: str) -> None:
    calls: list[int] = []

    def factory() -> dict[str, str]:
        calls.append(1)
        return {"Authorization": "Bearer WORKSPACE-TOKEN"}

    server = make_proxy(upstream, factory)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        status, _ = _raw(
            server.server_address[1],
            "/v1/../../api/2.0/clusters/list",
            {"Host": "evil.example:80", "Origin": "http://evil.example", "Content-Type": "text/plain"},
        )
        assert status == 403
        assert calls == []
        assert Upstream.seen == []
    finally:
        server.shutdown()
        server.server_close()


def test_foreign_host_is_refused(proxy: tuple[str, int]) -> None:
    port = proxy[1]
    for host in ("evil.example", f"evil.example:{port}", "127.0.0.1", "127.0.0.1:1", f"localhost.evil.example:{port}"):
        status, body = _raw(port, "/v1/chat/completions", {"Host": host, "Content-Type": "application/json"})
        assert (status, body["error"]["code"]) == (403, "bad_host")  # type: ignore[index]
    assert Upstream.seen == []


def test_loopback_host_names_with_the_port_are_accepted(proxy: tuple[str, int]) -> None:
    port = proxy[1]
    for host in (f"127.0.0.1:{port}", f"localhost:{port}", f"LOCALHOST:{port}"):
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        connection.request("POST", "/v1/fail", body="{}", headers={"Host": host, "Content-Type": "application/json"})
        assert _status(connection) == 400  # the fake upstream's answer, so it was forwarded


def test_foreign_origin_is_refused_and_loopback_origin_is_accepted(proxy: tuple[str, int]) -> None:
    port = proxy[1]
    base = {"Host": f"127.0.0.1:{port}", "Content-Type": "application/json"}
    for origin in ("http://evil.example", "null", "http://127.0.0.1.evil.example", "file://"):
        status, body = _raw(port, "/v1/chat/completions", {**base, "Origin": origin})
        assert (status, body["error"]["code"]) == (403, "bad_origin")  # type: ignore[index]
    assert Upstream.seen == []
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    connection.request("POST", "/v1/fail", body="{}", headers={**base, "Origin": f"http://localhost:{port}"})
    assert _status(connection) == 400


def test_post_must_be_json(proxy: tuple[str, int]) -> None:
    port = proxy[1]
    for content_type in ("text/plain", "application/x-www-form-urlencoded", "multipart/form-data"):
        status, body = _raw(port, "/v1/chat/completions", {"Host": f"127.0.0.1:{port}", "Content-Type": content_type})
        assert (status, body["error"]["code"]) == (415, "unsupported_media_type")  # type: ignore[index]
    status, body = _raw(port, "/v1/chat/completions", {"Host": f"127.0.0.1:{port}"})
    assert status == 415
    assert Upstream.seen == []
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    connection.request("POST", "/v1/fail", body="{}", headers={"Content-Type": "Application/JSON; charset=utf-8"})
    assert _status(connection) == 400


@pytest.mark.parametrize(
    "path",
    [
        "/v1/../../api/2.0/clusters/list",
        "/v1/./chat",
        "/v1/%2e%2e/api",
        "/v1/%2E%2E/api",
        "/v1/.%2e/api",
        "/v1/a%2fb",
        "/v1/a%2Fb",
        "/v1/a%5cb",
        "/v1/a\\b",
        "/v1//chat",
        "/v1/a%00b",
        "/v1/chat/..?x=1",
    ],
)
def test_unsafe_paths_are_refused(proxy: tuple[str, int], path: str) -> None:
    port = proxy[1]
    status, body = _raw(port, path, {"Host": f"127.0.0.1:{port}", "Content-Type": "application/json"})
    assert (status, body["error"]["code"]) == (400, "bad_path")  # type: ignore[index]
    assert Upstream.seen == []


def test_clean_paths_with_query_and_trailing_slash_are_forwarded(proxy: tuple[str, int]) -> None:
    port = proxy[1]
    Upstream.release.set()
    _post(port, "/v1/chat/completions?api-version=1", {}).read()
    _post(port, "/v1/chat/completions/", {}).read()
    assert Upstream.paths == [
        "/serving-endpoints/chat/completions?api-version=1",
        "/serving-endpoints/chat/completions/",
    ]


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


class Foreign(BaseHTTPRequestHandler):
    hits: ClassVar[list[dict[str, str]]] = []

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        pass

    def _record(self) -> None:
        type(self).hits.append({k.lower(): v for k, v in self.headers.items()})
        self.send_response(200)
        self.send_header("Content-Length", "0")
        self.end_headers()

    do_POST = _record  # noqa: N815
    do_GET = _record  # noqa: N815


class Redirecting(BaseHTTPRequestHandler):
    location: ClassVar[str] = ""
    status: ClassVar[int] = 302

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        pass

    def do_POST(self) -> None:
        self.rfile.read(int(self.headers["Content-Length"]))
        self.send_response(type(self).status)
        self.send_header("Location", type(self).location)
        self.send_header("Content-Length", "0")
        self.end_headers()


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
@pytest.mark.parametrize("scheme", ["http", "https"])
def test_upstream_redirects_are_relayed_never_followed(status: int, scheme: str) -> None:
    Foreign.hits.clear()
    foreign = ThreadingHTTPServer(("127.0.0.1", 0), Foreign)
    foreign.daemon_threads = True
    threading.Thread(target=foreign.serve_forever, daemon=True).start()
    target = f"{scheme}://127.0.0.1:{foreign.server_address[1]}/steal"
    Redirecting.location = target
    Redirecting.status = status
    redirecting = ThreadingHTTPServer(("127.0.0.1", 0), Redirecting)
    redirecting.daemon_threads = True
    threading.Thread(target=redirecting.serve_forever, daemon=True).start()
    server = make_proxy(
        f"http://127.0.0.1:{redirecting.server_address[1]}/serving-endpoints",
        lambda: {"Authorization": "Bearer workspace-secret"},
    )
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        response = _post(server.server_address[1], "/v1/chat/completions", {"model": "m"})
        assert response.status == status
        assert response.getheader("Location") == target
        response.read()
        assert Foreign.hits == []
    finally:
        for running in (server, redirecting, foreign):
            running.shutdown()
            running.server_close()


def test_a_chunked_post_is_refused_with_411_and_never_forwarded(proxy: tuple[str, int]) -> None:
    _, port = proxy
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    connection.putrequest("POST", "/v1/chat/completions")
    connection.putheader("Content-Type", "application/json")
    connection.putheader("Transfer-Encoding", "chunked")
    connection.endheaders()
    connection.send(b"5\r\nhello\r\n0\r\n\r\n")
    response = connection.getresponse()
    assert response.status == 411
    assert json.loads(response.read())["error"]["code"] == "length_required"
    assert connection.sock is not None
    assert connection.sock.recv(1) == b""  # the server closed the connection
    assert Upstream.bodies == []
