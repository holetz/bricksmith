"""The live mode of the browser harness: the real app as a subprocess against a Free Edition warehouse.

Nothing here runs unless ``BRICKSMITH_LIVE_PROFILE`` names the explicit profile, with ``BRICKSMITH_LIVE_WAREHOUSE`` and
``BRICKSMITH_LIVE_SCOPE`` (``catalog.schema`` of the monitoring tables). The profile is never defaulted and never
switched after a failure.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import TYPE_CHECKING

from tests.fixtures.local_server import HOST, free_port, listens, port_in_use

if TYPE_CHECKING:
    from collections.abc import Mapping

#: How many ports a start may try. Only a port that was taken leads to another one.
PORT_ATTEMPTS = 5
REQUIRED = ("BRICKSMITH_LIVE_PROFILE", "BRICKSMITH_LIVE_WAREHOUSE", "BRICKSMITH_LIVE_SCOPE")


def missing(environ: Mapping[str, str]) -> list[str]:
    """Return the live variables that are unset or empty, in order."""
    return [name for name in REQUIRED if not environ.get(name)]


@dataclass
class LiveHarness:
    """``bricksmith app --serving`` on a free local port, with the explicit profile."""

    profile: str
    warehouse: str
    scope: str
    startup_seconds: float = 90.0

    def __post_init__(self) -> None:
        """Pick a free port and build the address."""
        self._choose_port()
        self.process: subprocess.Popen[bytes] | None = None

    def _choose_port(self) -> None:
        self.port = free_port()
        self.url = f"http://{HOST}:{self.port}"

    @classmethod
    def from_environment(cls, environ: Mapping[str, str] | None = None) -> LiveHarness:
        """Build from the live variables; raises ``ValueError`` naming the missing ones."""
        environ = os.environ if environ is None else environ
        absent = missing(environ)
        if absent:
            msg = f"live mode needs {', '.join(absent)}"
            raise ValueError(msg)
        return cls(
            environ["BRICKSMITH_LIVE_PROFILE"], environ["BRICKSMITH_LIVE_WAREHOUSE"], environ["BRICKSMITH_LIVE_SCOPE"]
        )

    def command(self) -> list[str]:
        """Return the app command: explicit profile, serving on, one local port."""
        return [
            sys.executable, "-c", "from bricksmith.cli.main import main; raise SystemExit(main())",
            "--profile", self.profile, "app",
            "--warehouse", self.warehouse, "--scope", self.scope, "--serving",
            "--settings-table", f"{self.scope}.monitoring_settings",
            "--port", str(self.port), "--author", "live@example.com",
        ]  # fmt: skip

    def start(self) -> LiveHarness:
        """Start the app and wait until it answers; raise when it does not.

        The app binds the port by itself, so another process may take it first. Then, and only then, the app starts
        again on a new port, :data:`PORT_ATTEMPTS` times in all; any other failure is raised at once.
        """
        for left in reversed(range(PORT_ATTEMPTS)):
            output = self._start_once()
            if output is None:
                break
            if not left or not port_in_use(output, self.port):
                msg = f"the live app did not start: {output[-500:]}"
                raise RuntimeError(msg)
            self._choose_port()
        return self

    def _start_once(self) -> str | None:
        """Start the app on the chosen port; return nothing once it answers, else stop it and return its output."""
        self.process = subprocess.Popen(self.command(), stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        end = time.monotonic() + self.startup_seconds
        while time.monotonic() < end:
            if self.process.poll() is not None:
                break
            if listens(self.process.pid, self.port):  # the port may answer for the process that took it
                try:
                    with urllib.request.urlopen(self.url + "/", timeout=2):  # noqa: S310 - a local address
                        return None
                except (urllib.error.URLError, OSError):
                    pass
            time.sleep(0.5)
        return self.stop()

    def stop(self) -> str:
        """Stop the process and return what it printed."""
        if self.process is None:
            return ""
        if self.process.poll() is None:
            self.process.terminate()
        try:
            output, _ = self.process.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            self.process.kill()
            output, _ = self.process.communicate()
        self.process = None
        return output.decode(errors="replace")
