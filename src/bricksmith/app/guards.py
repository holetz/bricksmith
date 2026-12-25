"""The request guards of the monitoring app, as a plain ASGI middleware.

A request is served only when its ``Host`` is one of the allowed hosts (DNS-rebinding defence) and its method is
``GET`` or ``POST``. A change is accepted only as a ``POST`` with ``Content-Type: application/json`` and, when the
browser sends one, an ``Origin`` on an allowed host (a cross-site form can send neither), with a body of at most
:data:`MAX_BODY` bytes. A refusal is answered before routing, so it never builds operations or reaches a client.
Every response carries ``Cache-Control: no-store``, ``X-Content-Type-Options: nosniff`` and a content security policy
that allows only the app's own scripts and styles. An exception that no route answered stops here: the web server would
print its text, so the log gets its types and frames and the browser a plain ``500``.
"""

from __future__ import annotations

import json
import logging
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from bricksmith.failures import trail

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, MutableMapping

    type Scope = MutableMapping[str, Any]
    type Message = MutableMapping[str, Any]
    type Receive = Callable[[], Awaitable[Message]]
    type Send = Callable[[Message], Awaitable[None]]
    type ASGIApp = Callable[[Scope, Receive, Send], Awaitable[None]]

MAX_BODY = 64 * 1024
LOG = logging.getLogger("bricksmith.app")
SECURITY_HEADERS = (
    (b"cache-control", b"no-store"),
    (b"x-content-type-options", b"nosniff"),
    (b"content-security-policy", b"default-src 'self'; frame-ancestors 'self'"),
)


class Refused(Exception):  # noqa: N818 - a control-flow signal carrying an HTTP status
    """A request refused with an HTTP status and a message for the browser."""

    def __init__(self, status: int, message: str) -> None:
        """Keep the status and the message."""
        super().__init__(message)
        self.status, self.message = status, message


class Guards:
    """Refuse what the app must not serve, then pass the request (and a size-bounded body) to ``app``."""

    def __init__(self, app: ASGIApp, *, allowed_hosts: tuple[str, ...], max_body: int = MAX_BODY) -> None:
        """Wrap ``app``; ``allowed_hosts`` are ``host:port`` values compared without case."""
        self.app = app
        self.allowed_hosts = tuple(h.lower() for h in allowed_hosts)
        self.max_body = max_body

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Serve one ASGI connection."""
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}
        try:
            self.check(scope["method"], headers)
            body = await self._body(receive)
        except Refused as refused:
            await reply(send, refused.status, {"error": refused.message})
            return
        started = False

        async def watched(message: Message) -> None:
            nonlocal started
            started = started or message["type"] == "http.response.start"
            await send(message)

        try:
            await self.app(scope, _replay(body, receive), _secured(watched))
        except Exception as error:  # noqa: BLE001 - whatever escaped a route, its text reaches no log and no browser
            LOG.error("a request failed outside its route's answer: %s", trail(error))  # noqa: TRY400 - no text
            if not started:
                await reply(send, 500, {"error": "internal error"})

    def check(self, method: str, headers: dict[str, str]) -> None:
        """Raise :class:`Refused` when the request must not be served; ``headers`` have lower-case names."""
        if headers.get("host", "").lower() not in self.allowed_hosts:
            raise Refused(403, "host not allowed")
        if method not in ("GET", "POST"):
            raise Refused(405, "method not allowed")
        if method == "POST":
            if headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
                raise Refused(415, "a change must be sent as application/json")
            origin = headers.get("origin")
            if origin and urlsplit(origin).netloc.lower() not in self.allowed_hosts:
                raise Refused(403, "origin not allowed")
            length = headers.get("content-length", "0")
            if not length.isdigit():
                raise Refused(400, "invalid content-length")
            if int(length) > self.max_body:
                raise Refused(413, "request too large")

    async def _body(self, receive: Receive) -> bytes:
        """Read the whole request body, refusing it past ``max_body`` whatever ``Content-Length`` claimed."""
        chunks: list[bytes] = []
        size, more = 0, True
        while more:
            message = await receive()
            if message["type"] != "http.request":
                break
            chunk = message.get("body", b"")
            size += len(chunk)
            if size > self.max_body:
                raise Refused(413, "request too large")
            chunks.append(chunk)
            more = message.get("more_body", False)
        return b"".join(chunks)


def _replay(body: bytes, receive: Receive) -> Receive:
    """Hand the buffered body to the app once, then defer to the connection (a disconnect)."""
    sent = False

    async def replay() -> Message:
        nonlocal sent
        if sent:
            return await receive()
        sent = True
        return {"type": "http.request", "body": body, "more_body": False}

    return replay


def _secured(send: Send) -> Send:
    async def secured(message: Message) -> None:
        if message["type"] == "http.response.start":
            names = {k.lower() for k, _ in message.get("headers", [])}
            extra = [(k, v) for k, v in SECURITY_HEADERS if k not in names]
            message["headers"] = [*message.get("headers", []), *extra]
        await send(message)

    return secured


async def reply(send: Send, status: int, payload: object) -> None:
    """Send a complete JSON response with the security headers."""
    body = json.dumps(payload).encode()
    headers = [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]
    await send({"type": "http.response.start", "status": status, "headers": [*headers, *SECURITY_HEADERS]})
    await send({"type": "http.response.body", "body": body})


__all__ = ["MAX_BODY", "Guards", "Refused", "reply"]
