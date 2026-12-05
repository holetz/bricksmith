"""The local session of the portal: a per-run token, one-use nonces and the cookie a browser holds, as ASGI middleware.

The server mints a token for the run (or takes the one its parent passed through ``BRICKSMITH_PORTAL_TOKEN``, so a
desktop app that spawned it can call the API). A browser never sees the token in a URL: the handshake prints
``/auth?nonce=<n>``, and ``GET /auth`` exchanges that one-use nonce (expired after :data:`NONCE_SECONDS`) for the
cookie ``bricksmith_portal`` (HttpOnly, SameSite=Strict) answered ``200`` with a meta refresh to ``/``. No redirect:
the refresh is a same-site navigation, so the Strict cookie rides it in every browser.

Every other request needs the cookie or ``Authorization: Bearer <token>``, except ``GET /api/health``, which carries no
project data. ``POST /api/session/nonce`` mints a fresh nonce URL for a caller that already holds the token (the
parent reopening the browser). Secrets are compared in constant time.
"""

from __future__ import annotations

import hmac
import os
import secrets
import threading
import time
from http.cookies import SimpleCookie
from typing import TYPE_CHECKING
from urllib.parse import parse_qs

from bricksmith.app.guards import reply

if TYPE_CHECKING:
    from collections.abc import Callable

    from bricksmith.app.guards import ASGIApp, Receive, Scope, Send

COOKIE = "bricksmith_portal"
TOKEN_ENV = "BRICKSMITH_PORTAL_TOKEN"  # noqa: S105 - the variable's name, not a secret
NONCE_SECONDS = 120.0
MIN_TOKEN_LENGTH = 32
OPEN_PATHS = ("/api/health",)
_REFRESH = (
    '<!doctype html><html lang="en"><head><meta charset="utf-8">'
    '<meta http-equiv="refresh" content="0;url=/"><title>Opening the portal</title></head>'
    '<body><p>Opening the portal… <a href="/">continue</a></p></body></html>'
)
_SPENT = (
    '<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Portal link used</title></head>'
    "<body><p>This portal link was already used or has expired. "
    "Run <code>bricksmith portal open</code> (or open it from the desktop app) for a new one.</p></body></html>"
)


class Session:
    """The run's token and its outstanding nonces."""

    def __init__(self, token: str | None = None, *, clock: Callable[[], float] = time.monotonic) -> None:
        """Take ``token`` (at least :data:`MIN_TOKEN_LENGTH` characters) or mint one."""
        if token is not None and len(token) < MIN_TOKEN_LENGTH:
            msg = f"{TOKEN_ENV} must be at least {MIN_TOKEN_LENGTH} characters"
            raise ValueError(msg)
        self.token = token or secrets.token_urlsafe(32)
        self.clock = clock
        self._nonces: dict[str, float] = {}
        self._lock = threading.Lock()

    @classmethod
    def from_environment(cls) -> Session:
        """Return a session over the parent's token when it passed one, else a fresh token."""
        return cls(os.environ.get(TOKEN_ENV) or None)

    def mint(self) -> str:
        """Return a new one-use nonce."""
        nonce = secrets.token_urlsafe(24)
        with self._lock:
            now = self.clock()
            self._nonces = {n: at for n, at in self._nonces.items() if now - at < NONCE_SECONDS}
            self._nonces[nonce] = now
        return nonce

    def redeem(self, nonce: str) -> bool:
        """Spend ``nonce``: true only once, and only before it expires."""
        with self._lock:
            minted = self._nonces.pop(nonce, None)
        return minted is not None and self.clock() - minted < NONCE_SECONDS

    def holds(self, secret: str) -> bool:
        """Whether ``secret`` is the run's token (constant-time)."""
        return bool(secret) and hmac.compare_digest(secret.encode(), self.token.encode())

    def cookie(self) -> str:
        """Return the ``Set-Cookie`` value that carries the session."""
        return f"{COOKIE}={self.token}; HttpOnly; SameSite=Strict; Path=/"


def _headers(scope: Scope) -> dict[str, str]:
    return {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}


def _cookie(header: str) -> str:
    jar: SimpleCookie = SimpleCookie()
    try:
        jar.load(header)
    except Exception:  # noqa: BLE001 - a malformed cookie header authenticates nothing
        return ""
    found = jar.get(COOKIE)
    return found.value if found else ""


async def _html(send: Send, status: int, body: str, extra: list[tuple[bytes, bytes]] | None = None) -> None:
    data = body.encode()
    headers = [
        (b"content-type", b"text/html; charset=utf-8"),
        (b"content-length", str(len(data)).encode()),
        (b"referrer-policy", b"no-referrer"),
        *(extra or []),
    ]
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": data})


class LocalSession:
    """Admit a request only with the session's cookie or bearer token; exchange nonces at ``/auth``."""

    def __init__(self, app: ASGIApp, *, session: Session) -> None:
        """Wrap ``app``."""
        self.app, self.session = app, session

    def authenticated(self, headers: dict[str, str]) -> bool:
        """Whether the request carries the token, as the cookie or as a bearer."""
        scheme, _, credential = headers.get("authorization", "").partition(" ")
        if scheme.lower() == "bearer" and self.session.holds(credential.strip()):
            return True
        return self.session.holds(_cookie(headers.get("cookie", "")))

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Serve one ASGI connection."""
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path, method, headers = scope["path"], scope["method"], _headers(scope)
        if path == "/auth" and method == "GET":
            nonce = parse_qs(scope.get("query_string", b"").decode("latin-1")).get("nonce", [""])[0]
            if nonce and self.session.redeem(nonce):
                await _html(send, 200, _REFRESH, [(b"set-cookie", self.session.cookie().encode())])
            else:
                await _html(send, 401, _SPENT)
            return
        if path in OPEN_PATHS:
            await self.app(scope, receive, send)
            return
        if not self.authenticated(headers):
            if path.startswith("/api/"):
                await reply(send, 401, {"error": "open the portal through its link (bricksmith portal open)"})
            else:
                await _html(send, 401, _SPENT)
            return
        if path == "/api/session/nonce" and method == "POST":
            url = f"http://{headers.get('host', '')}/auth?nonce={self.session.mint()}"
            await reply(send, 200, {"url": url})
            return
        await self.app(scope, receive, send)


def link(session: Session, host: str, port: int) -> str:
    """Return the browser link of a fresh nonce for the portal at ``host:port``."""
    shown = f"[{host}]" if ":" in host else host
    return f"http://{shown}:{port}/auth?nonce={session.mint()}"


__all__ = ["COOKIE", "NONCE_SECONDS", "TOKEN_ENV", "LocalSession", "Session", "link"]
