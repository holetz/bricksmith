"""The offline browser harness of the portal: the real server on a free local port over fake panels.

Nothing here reaches a workspace. The panels are the built-in ``about`` and two fakes: ``queue`` (attention, two
items waiting, its own screen module written to a temporary directory) and ``warehouse`` (unavailable, so ``unknown``
with its reason).
"""

# ruff: noqa: ARG002 - the fakes keep the panel signatures

from __future__ import annotations

import socket
import threading
import time
from typing import TYPE_CHECKING, Any

import uvicorn

from bricksmith.portal.config import PortalConfig
from bricksmith.portal.panel import InboxItem, Panel, PortalContext, Summary
from bricksmith.portal.registry import Registry
from bricksmith.portal.server import create_portal
from bricksmith.portal.session import Session, link

if TYPE_CHECKING:
    from pathlib import Path

TOKEN = "b" * 40
#: The shell tests reason about the ``about`` built-in only; other built-ins have their own browser tests.
ABOUT_ONLY = ("bricksmith.portal.panels.about",)
QUEUE_SCREEN = """
import { html, useResource, ResourceView } from "/static/js/kit.js";
export default function Queue({ panel, view, tick }) {
  const rows = useResource(`/api/panels/${panel.id}/rows`, tick);
  return html`<section class="card" data-test="queue">
    <p data-test="view">view: ${view || "list"}</p>
    <${ResourceView} resource=${rows} isEmpty=${(d) => !d.rows.length} empty="No items.">${(d) =>
      html`<ul>${d.rows.map((r) => html`<li>${r}</li>`)}</ul>`}<//>
  </section>`;
}
"""


#: How long a portal may take to start on a loaded machine before the harness gives up (seconds).
STARTUP_SECONDS = 60


def serve(server: uvicorn.Server, thread: threading.Thread) -> None:
    """Start ``thread`` (running ``server``) and return once the server accepts connections.

    Fails at once when the thread dies before starting, and after :data:`STARTUP_SECONDS` when it never starts.
    """
    thread.start()
    deadline = time.monotonic() + STARTUP_SECONDS
    while not server.started:
        if not thread.is_alive():
            msg = "the portal's server thread ended before it started"
            raise RuntimeError(msg)
        if time.monotonic() > deadline:
            msg = f"the portal did not start within {STARTUP_SECONDS} s"
            raise RuntimeError(msg)
        time.sleep(0.02)


class Point:
    """A fake entry point."""

    def __init__(self, value: object) -> None:
        """Hold the panel."""
        self.name, self.value = "fake", value

    def load(self) -> object:
        """Return the panel."""
        return self.value


class Queue(Panel):
    """A panel with items waiting and a screen of its own."""

    id, title, section, order, source = "queue", "Review queue", "work", 10, "fake store"
    cli = "bricksmith queue list --project {project}"

    def __init__(self, screen: Path) -> None:
        """Point at the screen module written by the harness."""
        self.screen = screen

    def summary(self, ctx: PortalContext) -> Summary:
        """Two items wait."""
        return Summary("attention", 2, "two items wait for a review", self.source)

    def inbox(self, ctx: PortalContext) -> list[InboxItem]:
        """The two items."""
        return [InboxItem("queue", "a", "Review A"), InboxItem("queue", "b", "Review B")]

    def reads(self) -> dict[str, Any]:
        """One read, ``rows``."""
        return {"rows": lambda _ctx, _query: {"rows": ["Review A", "Review B"]}}


class Warehouse(Panel):
    """A panel whose dependency is missing."""

    id, title, section, source = "warehouse", "Warehouse usage", "data", "system tables"

    def available(self, ctx: PortalContext) -> str | None:
        """No warehouse is configured."""
        return "no warehouse configured ([portal] warehouse)"


class Harness:
    """The portal served on a free local port, with the fakes behind it."""

    def __init__(self, root: Path) -> None:
        """Write the fake screen, build the registry and the app, bound to a free port."""
        screen = root / "queue.js"
        screen.write_text(QUEUE_SCREEN, encoding="utf-8")
        project = root / "demo-project"
        project.mkdir()
        registry = Registry.load(builtins=ABOUT_ONLY, plugins=[Point(Queue(screen)), Point(Warehouse())])
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self.port = probe.getsockname()[1]
        self.url = f"http://127.0.0.1:{self.port}"
        self.session = Session(TOKEN)
        hosts = (f"127.0.0.1:{self.port}", f"localhost:{self.port}")
        self.app = create_portal(
            registry, project=project, config=PortalConfig(refresh_seconds=30), allowed_hosts=hosts,
            session=self.session,
        )  # fmt: skip
        self.server = uvicorn.Server(uvicorn.Config(self.app, host="127.0.0.1", port=self.port, log_level="error"))
        self._thread = threading.Thread(target=self.server.run, daemon=True)

    def link(self) -> str:
        """Return a fresh one-use link, as the handshake prints it."""
        return link(self.session, "127.0.0.1", self.port)

    def start(self) -> Harness:
        """Serve in a thread and wait until the server accepts connections."""
        serve(self.server, self._thread)
        return self

    def stop(self) -> None:
        """Stop serving."""
        self.server.should_exit = True
        self._thread.join(timeout=10)
