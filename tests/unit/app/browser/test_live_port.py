"""The live app binds its port by itself: a taken port leads to another one, and any other failure is shown at once."""

from __future__ import annotations

import sys
import urllib.request
from typing import Any

import pytest

from tests.fixtures.local_server import LocalServer
from tests.unit.app.browser import live
from tests.unit.app.browser.live import PORT_ATTEMPTS, LiveHarness

#: The app of the child process: the real uvicorn, started as ``bricksmith app`` starts it.
SERVE = """
import sys, uvicorn
async def app(scope, receive, send):
    await send({"type": "http.response.start", "status": 200, "headers": []})
    await send({"type": "http.response.body", "body": b"the live app"})
uvicorn.run(app, host="127.0.0.1", port=int(sys.argv[1]), log_level="warning", lifespan="off")
"""


async def thief(_scope: dict[str, Any], _receive: Any, send: Any) -> None:  # noqa: ANN401
    """The web server that took the port: it answers too."""
    await send({"type": "http.response.start", "status": 200, "headers": []})
    await send({"type": "http.response.body", "body": b"the thief"})


class Child(LiveHarness):
    """The live harness over a small child process; it counts its starts."""

    code = SERVE
    starts = 0

    def command(self) -> list[str]:
        """Return the child's command and count the start."""
        self.starts += 1
        return [sys.executable, "-c", self.code, str(self.port)]


def test_a_taken_port_leads_to_a_new_one(monkeypatch: pytest.MonkeyPatch) -> None:
    other = LocalServer()
    other.start(thief)
    real = live.free_port
    ports = iter([other.port])
    monkeypatch.setattr(live, "free_port", lambda: next(ports, None) or real())
    child = Child("Free", "w1", "workspace.demo")
    assert child.port == other.port
    try:
        child.start()
        assert child.starts == 2
        assert child.port != other.port
        with urllib.request.urlopen(child.url, timeout=5) as answer:  # noqa: S310 - a local address
            assert answer.read() == b"the live app"
    finally:
        child.stop()
        other.stop()


def test_ports_that_are_always_taken_end_after_a_fixed_number_of_starts(monkeypatch: pytest.MonkeyPatch) -> None:
    held = LocalServer()
    monkeypatch.setattr(live, "free_port", lambda: held.port)
    child = Child("Free", "w1", "workspace.demo")
    with pytest.raises(RuntimeError, match="address already in use"):
        child.start()
    assert child.starts == PORT_ATTEMPTS
    assert child.process is None


@pytest.mark.parametrize(
    "code",
    [
        "raise SystemExit('the warehouse is missing')",
        "import sys; sys.exit('the warehouse is missing: [Errno 98] address already in use')",
    ],
    ids=["another-failure", "another-address-in-use"],
)
def test_another_failure_is_shown_after_one_start(monkeypatch: pytest.MonkeyPatch, code: str) -> None:
    monkeypatch.setattr(Child, "code", code)
    child = Child("Free", "w1", "workspace.demo")
    with pytest.raises(RuntimeError, match="the live app did not start: the warehouse is missing"):
        child.start()
    assert child.starts == 1
    assert child.process is None
