"""The default Power BI transport never follows a redirect with the bearer token."""

from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import ClassVar

import pytest

from bricksmith.portal.bi import powerbi
from bricksmith.portal.bi.semantic import SemanticError


class _Target(BaseHTTPRequestHandler):
    hits: ClassVar[list[str | None]] = []

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        pass

    def _record(self) -> None:
        type(self).hits.append(self.headers.get("Authorization"))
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

    def _redirect(self) -> None:
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self.send_response(type(self).status)
        self.send_header("Location", type(self).location)
        self.send_header("Content-Length", "0")
        self.end_headers()

    do_GET = _redirect  # noqa: N815
    do_POST = _redirect  # noqa: N815


def _serve(handler: type[BaseHTTPRequestHandler]) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


@pytest.mark.parametrize("method", ["GET", "POST"])
@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
def test_a_redirect_is_an_error_and_the_foreign_host_receives_nothing(
    monkeypatch: pytest.MonkeyPatch, status: int, method: str
) -> None:
    monkeypatch.setattr(powerbi, "_SCHEME", "http://")
    _Target.hits.clear()
    target = _serve(_Target)
    _Redirecting.location = f"http://localhost:{target.server_address[1]}/evil?key=SECRET"
    _Redirecting.status = status
    redirecting = _serve(_Redirecting)
    try:
        with pytest.raises(SemanticError, match=f"HTTP {status} redirect to localhost refused") as caught:
            powerbi.urllib_http(
                method,
                f"http://127.0.0.1:{redirecting.server_address[1]}/groups/x",
                {"Authorization": "Bearer SECRET"},
                b"{}" if method == "POST" else None,
            )
        assert "SECRET" not in str(caught.value)
        assert _Target.hits == []
    finally:
        for running in (redirecting, target):
            running.shutdown()
            running.server_close()
