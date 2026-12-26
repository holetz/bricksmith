"""The server of the tests: its port is held from the choice to the end, and given back however the test ends."""

from __future__ import annotations

import asyncio
import errno
import os
import socket
import subprocess
import sys
import threading
import urllib.request
from typing import TYPE_CHECKING, Any

import pytest

from tests.fixtures import local_server
from tests.fixtures.local_server import HOST, LocalServer, Served, free_port, listens, port_in_use

if TYPE_CHECKING:
    from collections.abc import Iterator


async def hello(scope: dict[str, Any], _receive: Any, send: Any) -> None:  # noqa: ANN401
    """Answer every request with one word; an app with no lifespan, which uvicorn accepts."""
    if scope["type"] != "http":
        msg = "no lifespan"
        raise RuntimeError(msg)
    await send({"type": "http.response.start", "status": 200, "headers": []})
    await send({"type": "http.response.body", "body": b"hello"})


async def broken(scope: dict[str, Any], receive: Any, send: Any) -> None:  # noqa: ANN401
    """Fail while it starts."""
    assert scope["type"] == "lifespan"
    await receive()
    await send({"type": "lifespan.startup.failed", "message": "the source is missing"})


RELEASE = threading.Event()


async def stuck(scope: dict[str, Any], receive: Any, send: Any) -> None:  # noqa: ANN401
    """Do not end its start before the test releases it."""
    await asyncio.to_thread(RELEASE.wait, 30)
    await broken(scope, receive, send)


def can_bind(port: int) -> bool:
    """Whether another socket could take ``port``, with the option asyncio servers set."""
    with socket.socket() as other:
        other.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            other.bind((HOST, port))
            other.listen()
        except OSError as error:
            if error.errno != errno.EADDRINUSE:
                raise
            return False
        return True


def test_the_port_is_held_from_the_choice_to_the_stop() -> None:
    server = LocalServer()
    assert not can_bind(server.port)
    server.start(hello)
    assert not can_bind(server.port)
    with urllib.request.urlopen(server.url, timeout=5) as answer:  # noqa: S310 - a local address
        assert answer.read() == b"hello"
    server.stop()
    assert server.closed
    server.stop()  # a second stop changes nothing


@pytest.mark.filterwarnings("ignore::pytest.PytestUnhandledThreadExceptionWarning")  # how uvicorn ends a failed start
@pytest.mark.parametrize(
    ("app", "seconds", "said"),
    [(broken, 60.0, "ended before it started"), (stuck, 0.2, "did not start within 0.2 s")],
)
def test_a_start_that_fails_says_so_and_gives_the_port_back(
    monkeypatch: pytest.MonkeyPatch,
    app: Any,  # noqa: ANN401
    seconds: float,
    said: str,
) -> None:
    monkeypatch.setattr(local_server, "STOP_SECONDS", 0.2)  # the stuck one does not end when told to
    RELEASE.clear()
    server = LocalServer()
    try:
        with pytest.raises(RuntimeError, match=said):
            server.start(app, seconds=seconds)
        assert server.closed
        assert can_bind(server.port)
    finally:
        RELEASE.set()
    thread = server._thread  # noqa: SLF001 - the stuck thread ends with its test
    assert thread is not None
    thread.join(timeout=10)
    assert not thread.is_alive()


def test_a_thread_that_cannot_start_gives_the_port_back(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(_thread: threading.Thread) -> None:
        msg = "can't start new thread"
        raise RuntimeError(msg)

    server = LocalServer()
    with monkeypatch.context() as patch:
        patch.setattr(threading.Thread, "start", refuse)
        with pytest.raises(RuntimeError, match="new thread"):
            server.start(hello)
    assert server.closed


class Unfinished(Served):
    """A harness whose app fails to build after the port was chosen."""

    def __init__(self, seen: list[LocalServer]) -> None:
        self.hold_port()
        seen.append(self._local)
        msg = "no app"
        raise ValueError(msg)


def test_a_harness_never_started_leaves_its_port_to_the_end_of_the_test() -> None:
    built = Served()
    built.hold_port()
    held = [built._local]  # noqa: SLF001 - what the harness holds is the subject
    with pytest.raises(ValueError, match="no app"):
        Unfinished(held)
    assert [server.closed for server in held] == [False, False]
    local_server.close_unstarted()  # what the autouse fixture of the library runs after every test
    assert [server.closed for server in held] == [True, True]


@pytest.fixture(scope="module")
def left_by_the_test() -> Iterator[list[LocalServer]]:
    """What a test leaves unstarted; read after the test and its fixtures ended, the one of the library included."""
    left: list[LocalServer] = []
    yield left
    assert [server.closed for server in left] == [True]


def test_the_library_closes_what_a_test_never_started(left_by_the_test: list[LocalServer]) -> None:
    left_by_the_test.append(LocalServer())
    assert not left_by_the_test[0].closed


def test_only_a_taken_port_is_read_as_a_port_in_use() -> None:
    code = "import sys, uvicorn; uvicorn.run(None, host='127.0.0.1', port=int(sys.argv[1]), log_level='warning')"
    held = LocalServer()
    done = subprocess.run(
        [sys.executable, "-c", code.replace("None", "lambda scope: None"), str(held.port)],
        capture_output=True, text=True, timeout=60, check=False,
    )  # fmt: skip
    assert done.returncode != 0
    assert port_in_use(done.stderr, held.port)
    assert not port_in_use(done.stderr, held.port + 1)  # another port of the same process
    assert not port_in_use("", held.port)
    assert not port_in_use(f"cannot reach the warehouse on port {held.port}: address already in use", held.port)
    refused = f"[Errno 13] error while attempting to bind on address ('127.0.0.1', {held.port}): permission denied"
    assert not port_in_use(refused, held.port)


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="only /proc tells who listens")
def test_listens_names_the_process_that_holds_the_port() -> None:
    server = LocalServer()
    assert not listens(os.getpid(), server.port)  # bound, and not listening yet
    server.start(hello)
    try:
        assert listens(os.getpid(), server.port)
        assert not listens(os.getpid(), free_port())
        with subprocess.Popen([sys.executable, "-c", "input()"], stdin=subprocess.PIPE) as other:
            assert not listens(other.pid, server.port)
            other.communicate(b"\n")
        assert not listens(other.pid, server.port)  # it ended
    finally:
        server.stop()
