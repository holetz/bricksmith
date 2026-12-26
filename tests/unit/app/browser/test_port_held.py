"""Another process of a parallel suite cannot take the port of a browser harness before the harness serves on it."""

from __future__ import annotations

import socket
import urllib.error
import urllib.request
from typing import TYPE_CHECKING, Any

import pytest

from tests.unit.app.browser.harness import Harness
from tests.unit.portal.browser.harness import Harness as PortalHarness

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path


def _status(url: str) -> int:
    try:
        with urllib.request.urlopen(url, timeout=5) as answer:  # noqa: S310 - a local address
            return answer.status
    except urllib.error.HTTPError as refused:
        with refused:
            return refused.code


@pytest.mark.parametrize("reuse", [False, True], ids=["plain", "reuse-address"])
@pytest.mark.parametrize(
    ("build", "status"),
    [(lambda _root: Harness(), 200), (PortalHarness, 401)],  # the portal knows no visitor before the sign-in link
    ids=["app", "portal"],
)
def test_the_app_answers_although_another_socket_wants_its_port(
    build: Callable[[Path], Any], status: int, tmp_path: Path, *, reuse: bool
) -> None:
    harness = build(tmp_path)
    with socket.socket() as thief:
        if reuse:  # as uvicorn and asyncio set it on what they bind
            thief.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            thief.bind(("127.0.0.1", harness.port))
            thief.listen()
        except OSError:
            pass  # the harness holds the port
        harness.start()
        try:
            assert _status(f"{harness.url}/static/js/main.js") == status
        finally:
            harness.stop()
