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
pytestmark = pytest.mark.usefixtures("seed_bank")
NONE = {"sessions": [], "counts": {"active": 0, "idle": 0, "ended": 0}, "skipped": 0}
UNREAD = [{"source": "opencode", "title": "OpenCode", "reason": "OperationalError: unable to open database file"}]
MAIN, FIRST, SECOND, FREE = (
    "/work/seed-bank",
    "/work/seed-bank-slot-1",
    "/work/seed-bank-slot-2",
    "/work/seed-bank-slot-3",
)


#: The context of the Claude sessions whose last reply says it.
CONTEXT = {"ses_9c10": 128_450}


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
            context=CONTEXT.get(key), context_gap="compacted since the last reply" if key == "ses_22e1" else "",
            url="http://127.0.0.1:4096/session" if harness == "opencode" else "",
            resume=f"opencode --session {key}" if harness == "opencode" else f"claude --resume {key}",
            spec=spec,
        )
        for harness, key, title, directory, branch, state, age, subagents, tokens, cost, spec in rows
    ]  # fmt: skip


class SeedSessions(Sessions):
    """The sessions panel over the invented sessions instead of this machine's; ``patch`` changes what the read says."""

    def __init__(self, patch: dict[str, Any] | None = None) -> None:
        self.patch = patch or {}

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
                "unread": [],
                "roots": [MAIN, FIRST, SECOND, FREE],
                **self.patch,
            }

        return {"list": found}


class SeedBank(Harness):
    """The portal over the invented sessions."""

    def __init__(self, root: Path, patch: dict[str, Any] | None = None) -> None:
        """Build the registry and the app, bound to a free port."""
        project = root / "seed-bank"
        project.mkdir()
        registry = Registry.load(builtins=(), plugins=[Point(SeedSessions(patch))])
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
def seed_bank(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[SeedBank]:
    started = SeedBank(tmp_path, getattr(request, "param", None)).start()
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


def test_the_detail_says_the_context_or_why_not_and_nothing_for_totals_only(page: Page) -> None:
    page.sign_in("#/sessions")
    detail = page.page.locator("[data-test=detail]")
    expect(detail.locator("h2")).to_have_text("Plan the spring germination round")
    expect(detail).not_to_contain_text("Context")  # OpenCode keeps totals only
    page.page.click("[data-test=session][data-id=ses_9c10] button")
    expect(detail).to_contain_text("128,450 tokens at the last reply")
    page.page.click("[data-test=session][data-id=ses_22e1] button")
    expect(detail).to_contain_text("— · compacted since the last reply")
    assert page.console == []


@pytest.mark.parametrize("seed_bank", [NONE], indirect=True)
def test_no_session_is_said_only_when_every_source_answered(page: Page) -> None:
    page.sign_in("#/sessions")
    expect(page.page.locator("[data-test=sessions]")).to_have_text("No agent sessions found for this project.")


@pytest.mark.parametrize("seed_bank", [{**NONE, "unread": UNREAD}], indirect=True)
def test_a_source_that_could_not_be_read_is_not_no_session(page: Page) -> None:
    page.sign_in("#/sessions")
    screen = page.page.locator("[data-test=sessions]")
    expect(screen.locator("[data-test=unread]")).to_contain_text("1 source could not be read")
    expect(screen.locator("[data-test=unread]")).to_contain_text("OpenCode: OperationalError: unable to open database")
    expect(screen).to_contain_text("No session was read.")
    expect(screen).not_to_contain_text("No agent sessions found")
    assert violations(page.page) == []


@pytest.mark.parametrize("seed_bank", [{**NONE, "skipped": 3}], indirect=True)
def test_files_that_could_not_be_read_are_not_no_session(page: Page) -> None:
    page.sign_in("#/sessions")
    screen = page.page.locator("[data-test=sessions]")
    expect(screen).to_contain_text("No session was read: 3 entries could not be read.")
    expect(screen).not_to_contain_text("No agent sessions found")


@pytest.mark.parametrize(
    "seed_bank", [{"unread": UNREAD, "skipped": 0, "counts": {"active": 2, "idle": 0, "ended": 2}}], indirect=True
)
def test_the_figures_beside_a_source_not_read_are_floors(page: Page) -> None:
    page.sign_in("#/sessions")
    expect(page.page.locator("[data-test=session]")).to_have_count(5)
    figures = page.page.locator("[data-test=figures] .kpi")
    expect(figures.nth(0)).to_contain_text("at least 2")
    expect(figures.nth(1)).to_contain_text("not known: not everything was read · at least 2 ended")
    expect(figures.nth(2)).to_contain_text("at least 3 of 4")
    expect(figures.nth(3)).to_contain_text("at least 1.1M")
    expect(figures.nth(4)).to_contain_text("at least $3.55")
    expect(page.page.locator("[data-test=worktrees] li").nth(3)).to_contain_text("may be in use")
    expect(page.page.locator("[data-test=counts]")).to_have_text("5 of 5 sessions read")
    page.page.click("[data-test=filter] [data-value=idle]")
    page.page.select_option("[data-test=harness]", "claude-code")
    expect(page.page.locator("[data-test=table]")).to_contain_text("No session that was read matches these filters.")
    page.page.click("[data-test=filter] [data-value=all]")
    assert violations(page.page) == []
    page.shot("sessions-unread")
    assert page.console == []


WORKTREES = [{"source": "worktrees", "title": "Git worktrees", "reason": "git did not answer in 10 s"}]


@pytest.mark.parametrize("seed_bank", [{"unread": WORKTREES, "skipped": 0, "roots": [MAIN]}], indirect=True)
def test_worktrees_that_could_not_be_listed_are_said_and_the_sessions_stay(page: Page) -> None:
    page.sign_in("#/sessions")
    expect(page.page.locator("[data-test=session]")).to_have_count(5)
    expect(page.page.locator("[data-test=unread]")).to_contain_text("Git worktrees: git did not answer in 10 s")
    figures = page.page.locator("[data-test=figures] .kpi")
    expect(figures.nth(2).locator(".kpi-value")).to_have_text("at least 1")
    expect(figures.nth(2)).to_contain_text("in use")
    expect(figures.nth(2)).not_to_contain_text(" of ")
    expect(page.page.locator("[data-test=worktrees]")).to_contain_text("some worktrees could not be listed")
    assert violations(page.page) == []
    page.shot("sessions-worktrees-unread")
    assert page.console == []


@pytest.mark.parametrize("seed_bank", [{**NONE, "unplaced": 2}], indirect=True)
def test_transcripts_left_out_are_not_no_session(page: Page) -> None:
    page.sign_in("#/sessions")
    screen = page.page.locator("[data-test=sessions]")
    expect(screen).to_contain_text("No session was read: 2 transcripts with no working folder left out.")
    expect(screen).not_to_contain_text("No agent sessions found")
    assert violations(page.page) == []
    page.shot("sessions-unplaced-empty")
    assert page.console == []


@pytest.mark.parametrize("seed_bank", [{"skipped": 0, "unplaced": 1}], indirect=True)
def test_the_figures_beside_a_transcript_left_out_are_floors(page: Page) -> None:
    page.sign_in("#/sessions")
    expect(page.page.locator("[data-test=counts]")).to_have_text(
        "5 of 5 sessions · 1 transcript with no working folder left out"
    )
    expect(page.page.locator("[data-test=figures] .kpi").nth(0)).to_contain_text("at least 2")
    assert violations(page.page) == []
    page.shot("sessions-unplaced")
    assert page.console == []


@pytest.mark.parametrize("seed_bank", [{**NONE, "elsewhere": 1252}], indirect=True)
def test_only_transcripts_of_another_folder_is_no_session_and_says_them(page: Page) -> None:
    page.sign_in("#/sessions")
    expect(page.page.locator("[data-test=sessions]")).to_have_text(
        "No agent sessions found for this project. 1252 transcripts of another folder left out."
    )
    assert violations(page.page) == []
    page.shot("sessions-elsewhere-empty")
    assert page.console == []


@pytest.mark.parametrize("seed_bank", [{**NONE, "elsewhere": 1, "unread": UNREAD}], indirect=True)
def test_transcripts_of_another_folder_beside_a_source_not_read(page: Page) -> None:
    page.sign_in("#/sessions")
    screen = page.page.locator("[data-test=sessions]")
    expect(screen).to_contain_text("No session was read: 1 transcript of another folder left out.")
    expect(screen).not_to_contain_text("No agent sessions found")


@pytest.mark.parametrize("seed_bank", [{"skipped": 0, "elsewhere": 1252}], indirect=True)
def test_transcripts_of_another_folder_make_no_figure_a_floor(page: Page) -> None:
    page.sign_in("#/sessions")
    expect(page.page.locator("[data-test=counts]")).to_have_text(
        "5 of 5 sessions · 1252 transcripts of another folder left out"
    )
    values = page.page.locator("[data-test=figures] .kpi-value")
    expect(values.first).to_have_text("2")
    assert "at least" not in " ".join(values.all_inner_texts())
    assert violations(page.page) == []
    page.shot("sessions-elsewhere")
    assert page.console == []
