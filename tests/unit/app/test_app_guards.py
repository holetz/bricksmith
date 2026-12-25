"""The app's guards: the console's host, method, content-type, origin and size refusals, as an ASGI middleware."""
# ruff: noqa: PT018 - dense assertions

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

import pytest
from starlette.testclient import TestClient

from bricksmith.app.guards import MAX_BODY, Guards

if TYPE_CHECKING:
    from collections.abc import Iterator

HOST = "localhost:8765"
JSON = {"content-type": "application/json"}


class _Echo:
    """An ASGI app that records what reached it and echoes the body length."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, bytes]] = []

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:  # noqa: ANN401
        body = b""
        more = True
        while more:
            message = await receive()
            body += message.get("body", b"")
            more = message.get("more_body", False)
        self.calls.append((scope["method"], body))
        payload = str(len(body)).encode()
        await send({"type": "http.response.start", "status": 200, "headers": [(b"content-type", b"text/plain")]})
        await send({"type": "http.response.body", "body": payload})


@pytest.fixture
def guarded() -> tuple[TestClient, _Echo]:
    echo = _Echo()
    return TestClient(Guards(echo, allowed_hosts=(HOST,)), base_url=f"http://{HOST}"), echo


def test_an_allowed_request_passes_with_its_body_and_the_security_headers(guarded: tuple[TestClient, _Echo]) -> None:
    client, echo = guarded
    reply = client.get("/api/overview")
    assert reply.status_code == 200 and reply.headers["cache-control"] == "no-store"
    assert reply.headers["x-content-type-options"] == "nosniff"
    assert "unsafe-inline" not in reply.headers["content-security-policy"]
    posted = client.post("/api/stability/mark", content=b'{"a": "b"}', headers={**JSON, "origin": f"http://{HOST}"})
    assert posted.status_code == 200 and posted.text == "10"
    assert echo.calls == [("GET", b""), ("POST", b'{"a": "b"}')]


SECRET = "https://ana:s3cr3t@host"  # noqa: S105 - an invented one, looked for in what is shown and logged


def test_an_exception_no_route_answered_is_a_plain_500_and_its_text_reaches_no_log(
    caplog: pytest.LogCaptureFixture, capfd: pytest.CaptureFixture[str]
) -> None:
    async def broken(scope: Any, receive: Any, send: Any) -> None:  # noqa: ANN401, ARG001
        if scope["path"] == "/late":  # the answer began: nothing more can be said to the browser
            await send({"type": "http.response.start", "status": 200, "headers": []})
        try:
            raise OSError(SECRET)  # noqa: TRY301 - an invented secret
        except OSError as error:
            raise RuntimeError(SECRET) from error

    client = TestClient(Guards(broken, allowed_hosts=(HOST,)), base_url=f"http://{HOST}")
    reply = client.get("/early")
    assert (reply.status_code, reply.json()) == (500, {"error": "internal error"})
    assert reply.headers["cache-control"] == "no-store"
    assert client.get("/late").status_code == 200
    written = capfd.readouterr()
    assert "RuntimeError" in caplog.text and "caused by OSError" in caplog.text and "in broken" in caplog.text
    assert SECRET not in caplog.text + written.out + written.err + reply.text


def test_foreign_hosts_origins_methods_and_form_posts_never_reach_the_app(guarded: tuple[TestClient, _Echo]) -> None:
    client, echo = guarded
    assert client.get("/api/overview", headers={"host": "evil.example:8765"}).status_code == 403
    body = b'{"dataset": "orders"}'
    assert client.post("/api/stability/mark", content=body, headers={"content-type": "text/plain"}).status_code == 415
    form = {"content-type": "application/x-www-form-urlencoded"}
    assert client.post("/api/stability/mark", content=body, headers=form).status_code == 415
    assert client.post("/api/stability/mark", content=body).status_code == 415  # no content type at all
    refused = client.post("/api/stability/mark", content=body, headers={**JSON, "origin": "http://evil.example"})
    assert refused.status_code == 403 and refused.json() == {"error": "origin not allowed"}
    assert refused.headers["cache-control"] == "no-store"
    assert client.delete("/api/stability/mark").status_code == 405
    assert client.put("/api/stability/mark", content=body, headers=JSON).status_code == 405
    assert echo.calls == []


def test_an_oversized_body_is_refused_by_its_length_or_by_what_streams(guarded: tuple[TestClient, _Echo]) -> None:
    client, echo = guarded
    big = b" " * (MAX_BODY + 1)
    assert client.post("/api/stability/mark", content=big, headers=JSON).status_code == 413

    def chunks() -> Iterator[bytes]:  # streamed: no Content-Length to trust
        for _ in range(3):
            yield b" " * (MAX_BODY // 2)

    assert client.post("/api/stability/mark", content=chunks(), headers=JSON).status_code == 413
    assert echo.calls == []


def test_a_missing_host_and_an_invalid_length_are_refused() -> None:
    echo = _Echo()
    guards = Guards(echo, allowed_hosts=(HOST,))
    with pytest.raises(Exception, match="host not allowed"):
        guards.check("GET", {})
    with pytest.raises(Exception, match="content-length"):
        guards.check("POST", {"host": HOST, "content-type": "application/json", "content-length": "x"})
    guards.check("GET", {"host": HOST.upper()})  # host names compare without case


def test_a_non_http_scope_passes_through() -> None:
    seen: list[str] = []

    async def app(scope: Any, _receive: Any, _send: Any) -> None:  # noqa: ANN401
        seen.append(scope["type"])

    async def nothing() -> dict[str, Any]:
        return {}

    async def drop(_message: Any) -> None:  # noqa: ANN401
        return None

    asyncio.run(Guards(app, allowed_hosts=())({"type": "lifespan"}, nothing, drop))
    assert seen == ["lifespan"]
