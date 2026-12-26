"""OpenAI-compatible chat completions over a standard-library HTTP transport, with SSE streaming."""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from http.client import InvalidURL
from typing import TYPE_CHECKING, Protocol

from bricksmith._http import OPENER
from bricksmith.ai.base import (
    AIAuthError,
    AIProviderError,
    AIRateLimitError,
    AIRefusedError,
    AITimeoutError,
    Completion,
    Message,
    StreamEvent,
    TextDelta,
    Usage,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Mapping, Sequence

HTTP_UNAUTHORIZED = 401
HTTP_FORBIDDEN = 403
HTTP_TOO_MANY = 429
HTTP_BAD_REQUEST = 400
HTTP_OK_MAX = 299
_CONTENT_FILTER = "content_filter"
_NOT_AN_ADDRESS = "the configured address of the provider is not a valid URL"


class HttpResponse(Protocol):
    """What a transport returns: status, headers and the body, whole or by line."""

    status: int
    headers: Mapping[str, str]

    def read(self) -> bytes:
        """Return the whole body."""
        ...

    def iter_lines(self) -> Iterator[bytes]:
        """Yield the body line by line."""
        ...


class Transport(Protocol):
    """Send one POST; tests inject a fake."""

    def post(self, url: str, headers: Mapping[str, str], body: bytes, *, timeout: float) -> HttpResponse:
        """Return the response; HTTP error statuses are returned, never raised."""
        ...


@dataclass
class _UrllibResponse:
    status: int
    headers: Mapping[str, str]
    _raw: object

    def read(self) -> bytes:
        return self._raw.read()  # type: ignore[attr-defined]

    def iter_lines(self) -> Iterator[bytes]:
        yield from self._raw  # type: ignore[attr-defined]


class UrllibTransport:
    """The default transport: ``urllib.request`` with no third-party dependency, never following a redirect."""

    def post(self, url: str, headers: Mapping[str, str], body: bytes, *, timeout: float) -> HttpResponse:
        """Send the request; a socket timeout becomes ``AITimeoutError``."""
        try:
            request = urllib.request.Request(url, data=body, headers=dict(headers), method="POST")  # noqa: S310 - the URL is the configured endpoint
        except ValueError:
            raise AIProviderError(_NOT_AN_ADDRESS) from None
        try:
            raw = OPENER.open(request, timeout=timeout)
        except urllib.error.HTTPError as error:
            return _UrllibResponse(error.code, dict(error.headers.items()), error)
        except InvalidURL:
            raise AIProviderError(_NOT_AN_ADDRESS) from None
        except TimeoutError as error:
            raise AITimeoutError(_no_answer(url, timeout)) from error
        except urllib.error.URLError as error:
            if isinstance(error.reason, TimeoutError):
                raise AITimeoutError(_no_answer(url, timeout)) from error
            msg = f"cannot reach {_host(url)}: {error.reason}"
            raise AIProviderError(msg) from error
        return _UrllibResponse(raw.status, dict(raw.headers.items()), raw)


def _no_answer(url: str, timeout: float) -> str:
    return f"no answer from {_host(url)} within {timeout:g}s"


def _host(url: str) -> str:
    return url.split("/")[2] if "://" in url else url


def _error_detail(body: bytes) -> tuple[str, str]:
    """Return (code, message) from an OpenAI-style error body, tolerating anything else."""
    try:
        data = json.loads(body.decode("utf-8", "replace"))
    except ValueError:
        return "", body.decode("utf-8", "replace")[:200]
    error = data.get("error", data) if isinstance(data, dict) else {}
    if isinstance(error, str):
        return "", error[:200]
    if not isinstance(error, dict):
        return "", ""
    code = str(error.get("code") or error.get("type") or error.get("error_code") or "")
    message = str(error.get("message") or data.get("message") or "")[:200]
    return code, message


def raise_for_status(response: HttpResponse, provider: str) -> None:
    """Map a non-2xx response to the typed errors; the message carries status and codes only."""
    if response.status <= HTTP_OK_MAX:
        return
    code, message = _error_detail(response.read())
    detail = f"{provider}: HTTP {response.status}" + (f" {code}" if code else "") + (f": {message}" if message else "")
    if response.status in {HTTP_UNAUTHORIZED, HTTP_FORBIDDEN}:
        raise AIAuthError(detail)
    if response.status == HTTP_TOO_MANY:
        retry = {k.lower(): v for k, v in response.headers.items()}.get("retry-after")
        raise AIRateLimitError(detail + (f" (retry after {retry}s)" if retry else ""))
    if response.status == HTTP_BAD_REQUEST and _CONTENT_FILTER in (code + message).lower().replace(" ", "_"):
        raise AIRefusedError(detail)
    raise AIProviderError(detail)


def iter_sse(lines: Iterator[bytes]) -> Iterator[dict[str, object]]:
    """Yield the JSON objects of ``data:`` lines until ``[DONE]``."""
    for raw in lines:
        line = raw.decode("utf-8", "replace").strip()
        if not line.startswith("data:"):
            continue
        payload = line[len("data:") :].strip()
        if payload == "[DONE]":
            return
        try:
            event = json.loads(payload)
        except ValueError:
            continue
        if isinstance(event, dict):
            yield event


class OpenAICompatibleProvider:
    """Chat completions against ``<base_url>/chat/completions``."""

    #: The key of the provider's table that gives the address.
    address_key = "base_url"

    def __init__(  # noqa: PLR0913 - one keyword per documented setting
        self,
        base_url: str,
        *,
        model: str,
        api_key_env: str | None = None,
        headers_factory: Callable[[], Mapping[str, str]] | None = None,
        transport: Transport | None = None,
        timeout: float = 120.0,
        name: str = "openai",
    ) -> None:
        """Configure the endpoint; the key is read from ``api_key_env`` at call time, never stored."""
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.api_key_env = api_key_env
        self.headers_factory = headers_factory
        self.transport: Transport = transport or UrllibTransport()
        self.timeout = timeout
        self.name = name

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
        if self.headers_factory is not None:
            headers.update(self.headers_factory())
        elif self.api_key_env:
            key = os.environ.get(self.api_key_env)
            if not key:
                msg = f"{self.name}: environment variable {self.api_key_env} is not set"
                raise AIAuthError(msg, setting=f"[ai.providers.{self.name}] api_key_env")
            headers["Authorization"] = f"Bearer {key}"
        return headers

    def _body(
        self,
        messages: Sequence[Message],
        model: str,
        max_tokens: int,
        tools: Sequence[Mapping[str, object]] | None,
        *,
        stream: bool,
    ) -> bytes:
        body: dict[str, object] = {
            "model": model,
            "messages": [m.to_dict() for m in messages],
            "max_tokens": max_tokens,
            "stream": stream,
        }
        if stream:
            body["stream_options"] = {"include_usage": True}
        if tools:
            body["tools"] = [dict(t) for t in tools]
        return json.dumps(body).encode("utf-8")

    def _post(self, body: bytes) -> HttpResponse:
        url, headers = f"{self.base_url}/chat/completions", self._headers()
        try:
            response = self.transport.post(url, headers, body, timeout=self.timeout)
        except (AIProviderError, AITimeoutError) as error:  # nothing answered at the address
            error.setting = f"[ai.providers.{self.name}] {self.address_key}"
            raise
        raise_for_status(response, self.name)
        return response

    def complete(
        self,
        messages: Sequence[Message],
        *,
        model: str | None = None,
        max_tokens: int = 1024,
        tools: Sequence[Mapping[str, object]] | None = None,
    ) -> Completion:
        """Return the whole answer with usage and raw tool calls."""
        chosen = model or self.model
        started = time.monotonic()
        response = self._post(self._body(messages, chosen, max_tokens, tools, stream=False))
        try:
            data = json.loads(response.read().decode("utf-8"))
        except ValueError as error:
            msg = f"{self.name}: the answer is not JSON"
            raise AIProviderError(msg) from error
        choices = (data.get("choices") or [{}]) if isinstance(data, dict) else None
        choice = choices[0] if isinstance(choices, list) and choices else None
        if not isinstance(data, dict) or not isinstance(choice, dict):
            msg = f"{self.name}: the answer is not a chat completion object"
            raise AIProviderError(msg)
        if choice.get("finish_reason") == _CONTENT_FILTER:
            msg = f"{self.name}: the answer was filtered"
            raise AIRefusedError(msg)
        message = choice.get("message") or {}
        usage = data.get("usage") or {}
        if not isinstance(message, dict) or not isinstance(usage, dict):
            msg = f"{self.name}: the answer is not a chat completion object"
            raise AIProviderError(msg)
        return Completion(
            text=message.get("content") or "",
            usage=Usage(
                input_tokens=int(usage.get("prompt_tokens") or 0),
                output_tokens=int(usage.get("completion_tokens") or 0),
                model=str(data.get("model") or chosen),
                provider=self.name,
                latency_ms=int((time.monotonic() - started) * 1000),
            ),
            tool_calls=tuple(message.get("tool_calls") or ()),
        )

    def stream(
        self,
        messages: Sequence[Message],
        *,
        model: str | None = None,
        max_tokens: int = 1024,
        tools: Sequence[Mapping[str, object]] | None = None,
    ) -> Iterator[StreamEvent]:
        """Yield text deltas from the SSE stream, then one usage record."""
        chosen = model or self.model
        started = time.monotonic()
        response = self._post(self._body(messages, chosen, max_tokens, tools, stream=True))
        input_tokens = output_tokens = 0
        answered_model = chosen
        for event in iter_sse(response.iter_lines()):
            answered_model = str(event.get("model") or answered_model)
            usage = event.get("usage")
            if isinstance(usage, dict):
                input_tokens = int(usage.get("prompt_tokens") or input_tokens)
                output_tokens = int(usage.get("completion_tokens") or output_tokens)
            for choice in event.get("choices") or []:  # type: ignore[union-attr]
                if choice.get("finish_reason") == _CONTENT_FILTER:
                    msg = f"{self.name}: the answer was filtered"
                    raise AIRefusedError(msg)
                text = (choice.get("delta") or {}).get("content")
                if text:
                    yield TextDelta(text)
        yield Usage(
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            model=answered_model,
            provider=self.name,
            latency_ms=int((time.monotonic() - started) * 1000),
        )


__all__ = ["HttpResponse", "OpenAICompatibleProvider", "Transport", "UrllibTransport", "iter_sse"]
