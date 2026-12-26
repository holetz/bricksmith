"""The OpenAI-compatible provider against a fake transport: no network."""

from __future__ import annotations

import json
import subprocess
import sys
import threading
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import TYPE_CHECKING, ClassVar

import pytest

from bricksmith.ai import (
    AIAuthError,
    AIProviderError,
    AIRateLimitError,
    AIRefusedError,
    AITimeoutError,
    Message,
    OpenAICompatibleProvider,
    TextDelta,
    Usage,
    collect,
)

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping


@dataclass
class FakeResponse:
    status: int
    body: bytes = b""
    headers: dict[str, str] = field(default_factory=dict)

    def read(self) -> bytes:
        return self.body

    def iter_lines(self) -> Iterator[bytes]:
        yield from self.body.splitlines(keepends=True)


@dataclass
class FakeTransport:
    response: FakeResponse | None = None
    error: Exception | None = None
    calls: list[tuple[str, dict[str, str], dict[str, object]]] = field(default_factory=list)

    def post(self, url: str, headers: Mapping[str, str], body: bytes, *, timeout: float) -> FakeResponse:
        assert timeout > 0
        self.calls.append((url, dict(headers), json.loads(body)))
        if self.error is not None:
            raise self.error
        assert self.response is not None
        return self.response


def _sse(*events: object) -> bytes:
    lines = [f"data: {json.dumps(e)}\n\n" for e in events]
    return ("".join(lines) + "data: [DONE]\n\n").encode()


HELLO = [Message("system", "be brief"), Message("user", "hi")]


def _provider(transport: FakeTransport, **kwargs: object) -> OpenAICompatibleProvider:
    return OpenAICompatibleProvider("http://llm.test/v1/", model="m1", transport=transport, **kwargs)  # type: ignore[arg-type]


def test_complete_returns_text_usage_and_tool_calls(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LLM_KEY", "sk-secret")
    body = {
        "model": "m1-2026",
        "choices": [{"message": {"content": "hello", "tool_calls": [{"id": "t1"}]}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 7, "completion_tokens": 2},
    }
    transport = FakeTransport(FakeResponse(200, json.dumps(body).encode()))
    tools = [{"type": "function", "function": {"name": "f"}}]
    completion = _provider(transport, api_key_env="LLM_KEY").complete(HELLO, max_tokens=50, tools=tools)

    assert completion.text == "hello"
    assert completion.tool_calls == ({"id": "t1"},)
    assert (completion.usage.input_tokens, completion.usage.output_tokens) == (7, 2)
    assert (completion.usage.model, completion.usage.provider) == ("m1-2026", "openai")
    url, headers, sent = transport.calls[0]
    assert url == "http://llm.test/v1/chat/completions"
    assert headers["Authorization"] == "Bearer sk-secret"
    assert sent == {
        "model": "m1",
        "messages": [{"role": "system", "content": "be brief"}, {"role": "user", "content": "hi"}],
        "max_tokens": 50,
        "stream": False,
        "tools": tools,
    }


def test_stream_yields_deltas_then_one_usage() -> None:
    body = _sse(
        {"model": "m1", "choices": [{"delta": {"role": "assistant"}}]},
        {"model": "m1", "choices": [{"delta": {"content": "Hel"}}]},
        {"model": "m1", "choices": [{"delta": {"content": "lo"}, "finish_reason": "stop"}]},
        {"model": "m1", "choices": [], "usage": {"prompt_tokens": 3, "completion_tokens": 2}},
    )
    transport = FakeTransport(FakeResponse(200, b": keepalive\n" + body))
    events = list(_provider(transport).stream(HELLO, model="m2"))

    assert events[:2] == [TextDelta("Hel"), TextDelta("lo")]
    usage = events[-1]
    assert isinstance(usage, Usage)
    assert (usage.input_tokens, usage.output_tokens, usage.provider) == (3, 2, "openai")
    assert len(events) == 3
    sent = transport.calls[0][2]
    assert sent["model"] == "m2"
    assert sent["stream"] is True
    assert sent["stream_options"] == {"include_usage": True}
    assert "Authorization" not in transport.calls[0][1]


def test_collect_joins_a_stream() -> None:
    transport = FakeTransport(FakeResponse(200, _sse({"choices": [{"delta": {"content": "ok"}}]})))
    completion = collect(_provider(transport).stream(HELLO))
    assert completion.text == "ok"
    assert completion.usage.model == "m1"


def test_collect_without_usage_is_a_provider_error() -> None:
    with pytest.raises(AIProviderError):
        collect(iter([TextDelta("x")]))


@pytest.mark.parametrize(
    ("status", "body", "headers", "error"),
    [
        (401, b'{"error": {"message": "bad token"}}', {}, AIAuthError),
        (403, b"forbidden", {}, AIAuthError),
        (429, b'{"error": {"code": "rate_limit"}}', {"Retry-After": "12"}, AIRateLimitError),
        (400, b'{"error": {"code": "content_filter", "message": "blocked"}}', {}, AIRefusedError),
        (500, b"<html>oops</html>", {}, AIProviderError),
    ],
)
def test_http_errors_map_to_typed_errors(
    status: int, body: bytes, headers: dict[str, str], error: type[Exception], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LLM_KEY", "sk-never-shown")
    transport = FakeTransport(FakeResponse(status, body, headers))
    with pytest.raises(error) as raised:
        _provider(transport, api_key_env="LLM_KEY").complete(HELLO)
    assert "sk-never-shown" not in str(raised.value)
    if status == 429:
        assert "retry after 12s" in str(raised.value)


def test_filtered_finish_is_a_refusal() -> None:
    body = {"choices": [{"message": {"content": ""}, "finish_reason": "content_filter"}]}
    with pytest.raises(AIRefusedError):
        _provider(FakeTransport(FakeResponse(200, json.dumps(body).encode()))).complete(HELLO)
    stream = _sse({"choices": [{"delta": {}, "finish_reason": "content_filter"}]})
    with pytest.raises(AIRefusedError):
        list(_provider(FakeTransport(FakeResponse(200, stream))).stream(HELLO))


def test_timeout_from_the_transport_propagates() -> None:
    transport = FakeTransport(error=AITimeoutError("no answer"))
    with pytest.raises(AITimeoutError):
        _provider(transport).complete(HELLO)


@pytest.mark.parametrize("url", ["s3cr3t", "http://someone:s3cr3t@host.example/v1"])
def test_an_address_that_is_no_url_is_a_provider_error_that_names_the_key(url: str) -> None:
    with pytest.raises(AIProviderError, match="not a valid URL") as refused:
        OpenAICompatibleProvider(url, model="m", name="local").complete(HELLO)
    assert refused.value.setting == "[ai.providers.local] base_url"
    assert "s3cr3t" not in refused.value.message


def test_missing_key_variable_names_the_variable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ABSENT_KEY", raising=False)
    with pytest.raises(AIAuthError, match="ABSENT_KEY"):
        _provider(FakeTransport(FakeResponse(200)), api_key_env="ABSENT_KEY").complete(HELLO)


def test_headers_factory_wins_over_the_key() -> None:
    body = {"choices": [{"message": {"content": "x"}}]}
    transport = FakeTransport(FakeResponse(200, json.dumps(body).encode()))
    _provider(transport, headers_factory=lambda: {"Authorization": "Bearer fresh"}).complete(HELLO)
    assert transport.calls[0][1]["Authorization"] == "Bearer fresh"


def test_urllib_transport_timeout_maps_to_ai_timeout() -> None:
    import socket  # noqa: PLC0415

    from bricksmith.ai.openai_compat import UrllibTransport  # noqa: PLC0415

    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    port = server.getsockname()[1]
    try:
        with pytest.raises(AITimeoutError):
            UrllibTransport().post(f"http://127.0.0.1:{port}/v1/chat/completions", {}, b"{}", timeout=0.2)
    finally:
        server.close()


class _Target(BaseHTTPRequestHandler):
    hits: ClassVar[list[tuple[str, str | None]]] = []

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        pass

    def _record(self) -> None:
        type(self).hits.append((self.path, self.headers.get("Authorization")))
        self.send_response(200)
        self.send_header("Content-Length", "0")
        self.end_headers()

    do_GET = _record  # noqa: N815
    do_POST = _record  # noqa: N815


class _Redirecting(BaseHTTPRequestHandler):
    location: ClassVar[str] = ""
    status: ClassVar[int] = 302

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        pass

    def do_POST(self) -> None:
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self.send_response(type(self).status)
        self.send_header("Location", type(self).location)
        self.send_header("Content-Length", "0")
        self.end_headers()


def _serve(handler: type[BaseHTTPRequestHandler]) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
def test_urllib_transport_never_follows_a_redirect_with_the_token(status: int) -> None:
    from bricksmith.ai.openai_compat import UrllibTransport, raise_for_status  # noqa: PLC0415

    _Target.hits.clear()
    target = _serve(_Target)
    _Redirecting.location = f"http://127.0.0.1:{target.server_address[1]}/evil"
    _Redirecting.status = status
    redirecting = _serve(_Redirecting)
    try:
        response = UrllibTransport().post(
            f"http://127.0.0.1:{redirecting.server_address[1]}/v1/chat/completions",
            {"Authorization": "Bearer SECRET", "Content-Type": "application/json"},
            b"{}",
            timeout=5,
        )
        assert response.status == status
        with pytest.raises(AIProviderError, match=f"HTTP {status}"):
            raise_for_status(response, "test")
        assert _Target.hits == []
    finally:
        for running in (redirecting, target):
            running.shutdown()
            running.server_close()


def test_root_import_stays_light() -> None:
    code = "import sys, bricksmith; print(any(m.startswith('bricksmith.ai') for m in sys.modules))"
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "False"


@pytest.mark.parametrize(
    "body",
    [
        [],
        "text",
        None,
        {"choices": ["x"]},
        {"choices": "x"},
        {"choices": [{"message": "x"}]},
        {"choices": [{"message": {"content": "ok"}}], "usage": "x"},
    ],
)
def test_complete_maps_a_non_object_body_to_a_provider_error(body: object) -> None:
    with pytest.raises(AIProviderError):
        _provider(FakeTransport(FakeResponse(200, json.dumps(body).encode()))).complete(HELLO)
