"""A loopback OpenAI-compatible proxy that injects fresh workspace headers on every request.

Clients such as coding agents speak to ``http://127.0.0.1:<port>/v1`` with any key; the proxy drops
that key, asks the headers factory for fresh credentials and relays the upstream answer chunk by
chunk, so server-sent event streams flow as they arrive. Standard library only.
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import TYPE_CHECKING, cast

from bricksmith._http import OPENER
from bricksmith.errors import BricksmithError, ConfigError

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

LOOPBACK_HOSTS: frozenset[str] = frozenset({"127.0.0.1", "::1", "localhost"})
PREFIX = "/v1"
CHUNK = 65536
UPSTREAM_TIMEOUT = 600.0
HTTP_BAD_REQUEST = 400
HTTP_FORBIDDEN = 403
HTTP_NOT_FOUND = 404
HTTP_LENGTH_REQUIRED = 411
HTTP_UNSUPPORTED_MEDIA = 415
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


# A percent-encoded dot, separator or control character could smuggle a dot segment past the checks.
_UNSAFE_ESCAPE = re.compile(r"%(?:2[eEfF]|5[cC]|[01][0-9a-fA-F]|7[fF])")


def _host_is_loopback(value: str | None, port: int) -> bool:
    """Return whether a ``Host`` header names a loopback host with the bound ``port`` (DNS-rebinding defence)."""
    if not value:
        return False
    try:
        parts = urllib.parse.urlsplit(f"//{value}")
        bound = parts.port
    except ValueError:
        return False
    return parts.hostname in LOOPBACK_HOSTS and bound == port


def _origin_is_loopback(value: str) -> bool:
    """Return whether an ``Origin`` header is an http(s) origin on a loopback host."""
    try:
        parts = urllib.parse.urlsplit(value)
        host = parts.hostname
    except ValueError:
        return False
    return parts.scheme in {"http", "https"} and host in LOOPBACK_HOSTS


def _path_is_clean(target: str) -> bool:
    """Return whether the request path has no dot segments, backslashes, encoded separators or empty inner segments."""
    path = target.split("?", 1)[0]
    if "\\" in target or "#" in target or _UNSAFE_ESCAPE.search(path):
        return False
    segments = path.split("/")[1:]
    if segments and segments[-1] == "":
        segments = segments[:-1]
    return all(segment not in {"", ".", ".."} for segment in segments)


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

    def _post_refusal(self) -> tuple[int, str, str] | None:
        media = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
        if media != "application/json":
            return HTTP_UNSUPPORTED_MEDIA, "unsupported_media_type", "a POST must be application/json"
        if self.headers.get("Content-Length") is None:
            return HTTP_LENGTH_REQUIRED, "length_required", "a POST must carry a Content-Length, not a chunked body"
        return None

    def _refusal(self, method: str) -> tuple[int, str, str] | None:
        """Return ``(status, code, message)`` for a request that must never carry the workspace token."""
        if not (self.path == PREFIX or self.path.startswith((PREFIX + "/", PREFIX + "?"))):
            return HTTP_NOT_FOUND, "not_found", f"only {PREFIX}/... is proxied"
        if not _host_is_loopback(self.headers.get("Host"), int(self.proxy.server_address[1])):
            return HTTP_FORBIDDEN, "bad_host", "the Host header must be a loopback address with the proxy port"
        origin = self.headers.get("Origin")
        if origin is not None and not _origin_is_loopback(origin):
            return HTTP_FORBIDDEN, "bad_origin", "requests from a foreign origin are refused"
        if not _path_is_clean(self.path):
            return HTTP_BAD_REQUEST, "bad_path", "dot segments, backslashes and encoded separators are refused"
        if method == "POST":
            return self._post_refusal()
        return None

    def _forward(self, method: str) -> None:
        refusal = self._refusal(method)
        if refusal is not None:
            status, code, message = refusal
            self.close_connection = True
            self._json_error(status, code, message)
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
            response = OPENER.open(request, timeout=UPSTREAM_TIMEOUT)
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
