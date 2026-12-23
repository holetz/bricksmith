"""The sessions screen in Chromium over invented sessions: figures, worktrees, filters, detail and resume command."""

# ruff: noqa: ARG002 - the fake keeps the panel signature

from __future__ import annotations

import socket
import threading
import time
from typing import TYPE_CHECKING, Any

import pytest
import uvicorn
from playwright.sync_api import expect

from bricksmith.portal.agent_sessions.model import Session as AgentSession
from bricksmith.portal.config import PortalConfig
from bricksmith.portal.panels.sessions import Sessions
from bricksmith.portal.registry import Registry
from bricksmith.portal.server import create_portal
from bricksmith.portal.session import Session
from tests.unit.portal.browser.a11y import violations
from tests.unit.portal.browser.harness import TOKEN, Harness, Point

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping
    from pathlib import Path

    from tests.fixtures.portal_browser import Page

PORTAL_FIXTURE = "seed_bank"
MAIN, FIRST, SECOND, FREE = (
    "/work/seed-bank",
    "/work/seed-bank-slot-1",
    "/work/seed-bank-slot-2",
    "/work/seed-bank-slot-3",
)


def _found() -> list[AgentSession]:
    """Invented sessions of a seed bank's repository, newest first."""
    now = time.time()
    rows = [
        ("opencode", "ses_4b21", "Plan the spring germination round", MAIN, "main", "active", 20, 3, 488_000, 1.62, ""),
        ("claude-code", "ses_9c10", "Weigh accessions from the cold room log", FIRST, "plan/41-weights", "active",
         60, 1, 412_000, 1.30, "41"),
        ("opencode", "ses_71b0", "Viability views for the herbarium catalogue", SECOND, "plan/38-views", "idle",
         1_320, 0, 140_000, 0.44, "38"),
        ("claude-code", "ses_52d8", "Trace the humidity sensor dropout", MAIN, "main", "ended",
         7_400, 0, None, None, ""),
        ("claude-code", "ses_22e1", "Scout which labels read the old family names", FIRST, "main", "ended",
         90_000, 2, 61_000, 0.19, ""),
    ]  # fmt: skip
    return [
        AgentSession(
            harness, key, title, directory, branch, state, now - age, subagents, tokens, cost,
            url="http://127.0.0.1:4096/session" if harness == "opencode" else "",
            resume=f"opencode --session {key}" if harness == "opencode" else f"claude --resume {key}",
            spec=spec,
        )
        for harness, key, title, directory, branch, state, age, subagents, tokens, cost, spec in rows
    ]  # fmt: skip


class SeedSessions(Sessions):
    """The sessions panel over the invented sessions instead of this machine's."""

    def available(self, ctx: object) -> str | None:
        """Always has storage."""
        return None

    def summary(self, ctx: object) -> Any:  # noqa: ANN401
        """Two sessions are active."""
        from bricksmith.portal.panel import Summary  # noqa: PLC0415

        return Summary("running", text="2 active of 5 sessions", source=self.source)

    def reads(self) -> dict[str, Any]:
        """One read, ``list``."""

        def found(_ctx: object, _query: Mapping[str, str]) -> dict[str, Any]:
            return {
                "sessions": [s.payload() for s in _found()],
                "counts": {"active": 2, "idle": 1, "ended": 2},
                "skipped": 1,
                "roots": [MAIN, FIRST, SECOND, FREE],
            }

        return {"list": found}


class SeedBank(Harness):
    """The portal over the invented sessions."""

    def __init__(self, root: Path) -> None:
        """Build the registry and the app, bound to a free port."""
        project = root / "seed-bank"
        project.mkdir()
        registry = Registry.load(builtins=(), plugins=[Point(SeedSessions())])
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self.port = probe.getsockname()[1]
        self.url = f"http://127.0.0.1:{self.port}"
        self.session = Session(TOKEN)
        hosts = (f"127.0.0.1:{self.port}", f"localhost:{self.port}")
        self.app = create_portal(
            registry, project=project, config=PortalConfig(refresh_seconds=600), allowed_hosts=hosts,
            session=self.session,
        )  # fmt: skip
        self.server = uvicorn.Server(uvicorn.Config(self.app, host="127.0.0.1", port=self.port, log_level="error"))
        self._thread = threading.Thread(target=self.server.run, daemon=True)


@pytest.fixture
def seed_bank(tmp_path: Path) -> Iterator[SeedBank]:
    started = SeedBank(tmp_path).start()
    yield started  # type: ignore[misc]
    started.stop()


def test_sessions_show_figures_worktrees_filters_and_the_chosen_detail(page: Page) -> None:
    page.sign_in("#/sessions")
    rows = page.page.locator("[data-test=session]")
    expect(rows).to_have_count(5)
    expect(page.page.locator("[data-test=figures]")).to_contain_text("3 of 4")
    expect(page.page.locator("[data-test=worktrees] li")).to_have_count(4)
    expect(page.page.locator("[data-test=counts]")).to_have_text("5 of 5 sessions · 1 unreadable skipped")
    detail = page.page.locator("[data-test=detail]")
    expect(detail.locator("h2")).to_have_text("Plan the spring germination round")
    expect(detail.locator("a.primary")).to_have_attribute("href", "http://127.0.0.1:4096/session")

    page.page.click("[data-test=filter] [data-value=ended]")
    expect(rows).to_have_count(2)
    expect(detail.locator("h2")).to_have_text("Trace the humidity sensor dropout")
    expect(detail.locator("[data-test=resume]")).to_have_text("claude --resume ses_52d8")
    page.page.select_option("[data-test=harness]", "opencode")
    expect(rows).to_have_count(0)

    page.page.locator("[data-test=worktrees] button").nth(2).click()
    expect(rows).to_have_count(5)
    expect(detail.locator("h2")).to_have_text("Viability views for the herbarium catalogue")
    expect(page.page.locator("tr.selected")).to_have_attribute("data-id", "ses_71b0")
    assert page.page.locator("[style]").count() == 0
    for _ in range(2):
        assert violations(page.page) == []
        page.page.click("[data-test=theme]")
    page.shot("sessions")
    assert page.console == []
