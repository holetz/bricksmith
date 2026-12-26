"""A web app of a test on a local port that nobody can take between the choice of the port and the start.

:class:`LocalServer` binds port 0 and keeps that socket open until the server has run on it, so the number is known
before the app is built (its allowed hosts need it) and stays the test's own. A harness gets this from :class:`Served`.
``tests/contract/test_local_ports.py`` refuses a test file that chooses a port in any other way.

The socket is bound without ``SO_REUSEADDR``. With it, and until the server listens, another socket that sets the
option too, as every asyncio server does, could bind the same port and listen first.

A server that runs as a process of its own cannot take the socket. It starts on a :func:`free_port` and, only when
:func:`port_in_use` says so, once more on another one.
"""

from __future__ import annotations

import errno
import re
import socket
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any, Self

import pytest

if TYPE_CHECKING:
    from collections.abc import Iterator

HOST = "127.0.0.1"
#: How long a server may take to start on a loaded machine before the test gives up (seconds).
STARTUP_SECONDS = 60.0
#: How long a server may take to end after it was told to (seconds).
STOP_SECONDS = 10.0
_unstarted: set[LocalServer] = set()


class LocalServer:
    """One app served in a thread, on a port held since this object was built."""

    def __init__(self) -> None:
        """Choose the port and hold it."""
        self._socket = socket.socket()
        try:
            self._socket.bind((HOST, 0))
        except OSError:
            self._socket.close()
            raise
        self.port: int = self._socket.getsockname()[1]
        self.url = f"http://{HOST}:{self.port}"
        self._server: Any = None
        self._thread: threading.Thread | None = None
        _unstarted.add(self)

    @property
    def closed(self) -> bool:
        """Whether the port was given back."""
        return self._socket.fileno() == -1

    def start(self, app: Any, *, seconds: float = STARTUP_SECONDS) -> None:  # noqa: ANN401 - any ASGI app
        """Serve ``app`` and return once connections are accepted.

        Raises at once when the server ends before that, and after ``seconds`` when it never gets there; the port is
        given back either way.
        """
        import uvicorn  # noqa: PLC0415 - the root conftest loads this module for tests that never serve

        _unstarted.discard(self)
        try:
            self._server = uvicorn.Server(uvicorn.Config(app, log_level="error"))
            thread = threading.Thread(target=self._server.run, kwargs={"sockets": [self._socket]}, daemon=True)
            thread.start()
            self._thread = thread
            self._wait(thread, seconds)
        except BaseException:
            self.stop()
            raise

    def _wait(self, thread: threading.Thread, seconds: float) -> None:
        deadline = time.monotonic() + seconds
        while not self._server.started:
            if not thread.is_alive():
                msg = "the server's thread ended before it started"
                raise RuntimeError(msg)
            if time.monotonic() > deadline:
                msg = f"the server did not start within {seconds:g} s"
                raise RuntimeError(msg)
            time.sleep(0.02)

    def stop(self) -> None:
        """End the server, if it runs, and give the port back."""
        _unstarted.discard(self)
        try:
            if self._thread is not None:
                self._server.should_exit = True
                self._thread.join(timeout=STOP_SECONDS)
        finally:
            self._socket.close()


class Served:
    """A harness whose ``app`` runs on a :class:`LocalServer`; it holds its port before it builds the app."""

    app: Any
    port: int
    url: str
    _local: LocalServer

    def hold_port(self) -> None:
        """Choose the port, keep it and set ``port`` and ``url``."""
        self._local = LocalServer()
        self.port, self.url = self._local.port, self._local.url

    def start(self) -> Self:
        """Serve ``app`` in a thread and wait until the server accepts connections."""
        self._local.start(self.app)
        return self

    def stop(self) -> None:
        """Stop serving."""
        self._local.stop()


def close_unstarted() -> None:
    """Give back every port that was held and never served."""
    for server in tuple(_unstarted):
        server.stop()


@pytest.fixture(autouse=True)
def _ports_never_served() -> Iterator[None]:
    """Close, after each test, the port of a harness that was built and not started or whose app failed to build."""
    yield
    close_unstarted()


def free_port() -> int:
    """Return a port that was free a moment ago, for a process that has to bind it by itself."""
    held = LocalServer()
    held.stop()
    return held.port


def port_in_use(output: str, port: int) -> bool:
    """Whether a server process that printed ``output`` ended because ``port`` was taken."""
    taken = rf"\[Errno {errno.EADDRINUSE}\] error while attempting to bind on address \('{re.escape(HOST)}', {port}\)"
    return re.search(taken, output) is not None


def listens(pid: int, port: int) -> bool:
    """Whether process ``pid`` itself listens on ``port``; true on a system with no ``/proc`` to tell.

    An answer from the port proves nothing by itself: the process that took it may be a web server too.
    """
    if not Path("/proc/self/net/tcp").exists():
        return True
    try:
        lines = Path(f"/proc/{pid}/net/tcp").read_text(encoding="ascii").splitlines()[1:]
        descriptors = list(Path(f"/proc/{pid}/fd").iterdir())
    except OSError:  # the process ended
        return False
    rows = [line.split() for line in lines]
    listening = {f"socket:[{row[9]}]" for row in rows if row[3] == "0A" and int(row[1].rsplit(":", 1)[1], 16) == port}
    return any(_target(descriptor) in listening for descriptor in descriptors)


def _target(descriptor: Path) -> str:
    try:
        return str(descriptor.readlink())
    except OSError:  # closed since the directory was listed
        return ""
