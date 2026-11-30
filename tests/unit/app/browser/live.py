"""The live mode of the browser harness: the real app as a subprocess against a Free Edition warehouse.

Nothing here runs unless ``BRICKSMITH_LIVE_PROFILE`` names the explicit profile, with ``BRICKSMITH_LIVE_WAREHOUSE`` and
``BRICKSMITH_LIVE_SCOPE`` (``catalog.schema`` of the monitoring tables). The profile is never defaulted and never
switched after a failure.
"""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping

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
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self.port = probe.getsockname()[1]
        self.url = f"http://127.0.0.1:{self.port}"
        self.process: subprocess.Popen[bytes] | None = None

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
        """Start the app and wait until it answers; stop it and raise when it does not."""
        self.process = subprocess.Popen(self.command(), stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        end = time.monotonic() + self.startup_seconds
        while time.monotonic() < end:
            if self.process.poll() is not None:
                break
            try:
                with urllib.request.urlopen(self.url + "/", timeout=2):  # noqa: S310 - a local address
                    return self
            except (urllib.error.URLError, OSError):
                time.sleep(0.5)
        output = self.stop()
        msg = f"the live app did not start: {output[-500:]}"
        raise RuntimeError(msg)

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
