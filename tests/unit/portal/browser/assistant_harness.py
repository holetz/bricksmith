"""The assistant's browser harness: the real portal over a fake panel and a scripted fake provider, no workspace."""

# ruff: noqa: ARG002, ANN401 - the fakes keep the provider and panel signatures

from __future__ import annotations

import socket
import threading
import time
from typing import TYPE_CHECKING, Any

import uvicorn

from bricksmith.ai.base import Completion, Message, TextDelta, Usage, collect
from bricksmith.portal.assistant import Assistant, ConversationStore, Limits
from bricksmith.portal.config import PortalConfig
from bricksmith.portal.panel import Panel, PortalContext, Summary
from bricksmith.portal.registry import BUILTINS, Registry
from bricksmith.portal.server import create_portal
from bricksmith.portal.session import Session, link

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence
    from pathlib import Path

TOKEN = "c" * 40
PROVIDERS = [
    {"name": "gateway", "kind": "databricks", "model": "endpoint-a", "default": True},
    {"name": "local", "kind": "claude-cli", "model": "", "default": False},
]


class Point:
    """A fake entry point."""

    def __init__(self, value: object) -> None:
        """Hold the panel."""
        self.name, self.value = "fake", value

    def load(self) -> object:
        """Return the panel."""
        return self.value


# The built-in jobs panel would take the fake's id first; the drawer is proven over the fake.
FAKE_OWNS_JOBS = tuple(name for name in BUILTINS if name != "bricksmith.portal.panels.jobs")


class Jobs(Panel):
    """A panel with a read the assistant may use."""

    id, title, section, order, source = "jobs", "Jobs", "engineering", 10, "fake"

    def summary(self, ctx: PortalContext) -> Summary:
        """One failure."""
        return Summary("attention", 1, "one job failed", self.source)

    def reads(self) -> dict[str, Any]:
        """One read, ``failed``."""
        return {"failed": lambda _ctx, _query: {"failed": ["nightly"]}}


class Fake:
    """Answers by echoing the question and the chosen model; asks for one read when the question says so."""

    name = "fake"

    def __init__(self) -> None:
        """Record every call the portal makes."""
        self.calls: list[dict[str, Any]] = []

    def complete(self, messages: Sequence[Message], **kwargs: Any) -> Completion:
        """Join the stream."""
        return collect(self.stream(messages, **kwargs))

    def stream(self, messages: Sequence[Message], *, model: str | None = None, max_tokens: int = 1024,
               tools: object = None) -> Iterator[TextDelta | Usage]:  # fmt: skip
        """Stream a scripted answer."""
        self.calls.append({"messages": list(messages), "model": model})
        last = messages[-1].content
        if last.startswith("Tool result"):
            yield TextDelta("The nightly job failed.")
        elif "failed?" in last:
            yield TextDelta('<tool>{"panel": "jobs", "read": "failed"}</tool>')
        else:
            for piece in ("You ", "asked: ", f"[{model or 'endpoint-a'}]"):
                yield TextDelta(piece)
                time.sleep(0.02)
        yield Usage(40, 12, model or "endpoint-a", "fake", 5)


class AssistantHarness:
    """The portal on a free local port with the fake provider behind the assistant."""

    def __init__(self, root: Path) -> None:
        """Build the app and the fake provider."""
        project = root / "demo-project"
        project.mkdir()
        self.fake = Fake()
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self.port = probe.getsockname()[1]
        self.url = f"http://127.0.0.1:{self.port}"
        self.session = Session(TOKEN)
        self.app = create_portal(
            Registry.load(builtins=FAKE_OWNS_JOBS, plugins=[Point(Jobs())]),
            project=project,
            config=PortalConfig(refresh_seconds=30),
            allowed_hosts=(f"127.0.0.1:{self.port}", f"localhost:{self.port}"),
            session=self.session,
            assistant=lambda portal: Assistant(
                portal, limits=Limits(), store_for=lambda _who: ConversationStore(root / "state"),
                make=lambda _name: self.fake, providers=lambda: PROVIDERS,
            ),
        )  # fmt: skip
        self.server = uvicorn.Server(uvicorn.Config(self.app, host="127.0.0.1", port=self.port, log_level="error"))
        self._thread = threading.Thread(target=self.server.run, daemon=True)

    def link(self) -> str:
        """Return a fresh one-use link."""
        return link(self.session, "127.0.0.1", self.port)

    def start(self) -> AssistantHarness:
        """Serve in a thread and wait until the server accepts connections."""
        self._thread.start()
        for _ in range(200):
            if self.server.started:
                return self
            time.sleep(0.05)
        msg = "the portal did not start"
        raise RuntimeError(msg)

    def stop(self) -> None:
        """Stop serving."""
        self.server.should_exit = True
        self._thread.join(timeout=10)
