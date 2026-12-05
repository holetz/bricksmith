"""A loopback OpenAI-compatible proxy that injects fresh workspace headers on every request.

Clients such as coding agents speak to ``http://127.0.0.1:<port>/v1`` with any key; the proxy drops
that key, asks the headers factory for fresh credentials and relays the upstream answer chunk by
chunk, so server-sent event streams flow as they arrive. Standard library only.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import TYPE_CHECKING, cast

from bricksmith.errors import BricksmithError, ConfigError

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

LOOPBACK_HOSTS: frozenset[str] = frozenset({"127.0.0.1", "::1", "localhost"})
PREFIX = "/v1"
CHUNK = 65536
UPSTREAM_TIMEOUT = 600.0
HTTP_NOT_FOUND = 404
HTTP_BAD_GATEWAY = 502
# Credentials the client sent are discarded; hop-by-hop headers are never forwarded.
_DROP_REQUEST = frozenset(
    {
        "authorization",
        "x-api-key",
        "api-key",
        "proxy-authorization",
        "host",
        "content-length",
        "connection",
        "keep-alive",
        "transfer-encoding",
        "te",
        "upgrade",
        "accept-encoding",
    }
)
_DROP_RESPONSE = frozenset({"connection", "keep-alive", "transfer-encoding", "content-length"})


def check_loopback(host: str) -> str:
    """Return ``host`` when it is a loopback address; anything else would expose the token."""
    if host not in LOOPBACK_HOSTS:
        msg = f"the AI proxy binds only to loopback ({', '.join(sorted(LOOPBACK_HOSTS))}), not {host!r}"
        raise ConfigError(msg)
    return host


class ProxyServer(ThreadingHTTPServer):
    """The bound proxy: its upstream base and the factory of fresh credentials."""

    daemon_threads = True

    def __init__(
        self, address: tuple[str, int], upstream: str, headers_factory: Callable[[], Mapping[str, str]]
    ) -> None:
        """Bind ``address`` and remember where and how to forward."""
        self.upstream = upstream.rstrip("/")
        self.headers_factory = headers_factory
        super().__init__(address, _Handler)


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    @property
    def proxy(self) -> ProxyServer:
        return cast("ProxyServer", self.server)

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002 - the base class names it
        """Stay quiet: request lines would carry prompts' paths into logs."""

    def _json_error(self, status: int, code: str, message: str) -> None:
        body = json.dumps({"error": {"code": code, "message": message}}).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _forward(self, method: str) -> None:
        if not (self.path == PREFIX or self.path.startswith((PREFIX + "/", PREFIX + "?"))):
            self._json_error(HTTP_NOT_FOUND, "not_found", f"only {PREFIX}/... is proxied")
            return
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else None
        headers = {k: v for k, v in self.headers.items() if k.lower() not in _DROP_REQUEST}
        try:
            headers.update(self.proxy.headers_factory())
        except BricksmithError as error:
            self._json_error(HTTP_BAD_GATEWAY, "auth", error.message)
            return
        except Exception as error:  # noqa: BLE001 - any credential failure becomes a gateway error, never a crash
            self._json_error(HTTP_BAD_GATEWAY, "auth", f"cannot obtain workspace credentials: {type(error).__name__}")
            return
        url = self.proxy.upstream + self.path[len(PREFIX) :]
        request = urllib.request.Request(url, data=body, headers=headers, method=method)  # noqa: S310 - configured upstream
        try:
            response = urllib.request.urlopen(request, timeout=UPSTREAM_TIMEOUT)  # noqa: S310
        except urllib.error.HTTPError as error:
            response = error
        except (urllib.error.URLError, TimeoutError) as error:
            reason = getattr(error, "reason", error)
            self._json_error(HTTP_BAD_GATEWAY, "upstream_unreachable", f"upstream not reachable: {reason}")
            return
        with response:
            self._relay(response)

    def _relay(self, response: urllib.error.HTTPError | object) -> None:
        status = getattr(response, "status", None) or getattr(response, "code", HTTP_BAD_GATEWAY)
        self.send_response(int(status))
        for key, value in response.headers.items():  # type: ignore[attr-defined]
            if key.lower() not in _DROP_RESPONSE:
                self.send_header(key, value)
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        read = getattr(response, "read1", None) or response.read  # type: ignore[attr-defined]
        while chunk := read(CHUNK):
            self.wfile.write(f"{len(chunk):x}\r\n".encode() + chunk + b"\r\n")
            self.wfile.flush()
        self.wfile.write(b"0\r\n\r\n")
        self.wfile.flush()

    def do_POST(self) -> None:
        """Forward a POST."""
        self._forward("POST")

    def do_GET(self) -> None:
        """Forward a GET (for example ``/v1/models``)."""
        self._forward("GET")


def make_proxy(
    upstream: str,
    headers_factory: Callable[[], Mapping[str, str]],
    *,
    host: str = "127.0.0.1",
    port: int = 0,
) -> ProxyServer:
    """Bind the proxy on loopback; ``port=0`` picks a free port. Call ``serve_forever`` to run it."""
    return ProxyServer((check_loopback(host), port), upstream, headers_factory)


def proxy_url(server: ThreadingHTTPServer) -> str:
    """Return the base URL clients use, ending in ``/v1``."""
    host, port = server.server_address[:2]
    shown = f"[{host}]" if ":" in str(host) else str(host)
    return f"http://{shown}:{port}{PREFIX}"
