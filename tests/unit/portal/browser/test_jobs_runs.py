"""The jobs and runs screens in Chromium, offline: the real portal over a fake Jobs API, a run log and traces."""

from __future__ import annotations

import json
import socket
import threading
import time
from datetime import timedelta
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest
from playwright.sync_api import expect

from bricksmith.app.access import Access
from bricksmith.portal import jobsource
from bricksmith.portal.config import PortalConfig
from bricksmith.portal.panels.jobs import Jobs
from bricksmith.portal.panels.runs import TRACES, Runs
from bricksmith.portal.registry import Registry
from bricksmith.portal.server import create_portal
from bricksmith.portal.session import Session, link
from tests.unit.portal.test_portal_jobsource import NOW
from tests.unit.portal.test_portal_jobsource import Jobs as FakeJobs
from tests.unit.portal.test_portal_runs import START, TRACE, write_log

uvicorn = pytest.importorskip("uvicorn")

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from tests.unit.portal.browser.conftest import Page

TOKEN = "d" * 40


class Point:
    """A fake entry point."""

    def __init__(self, value: object) -> None:
        """Hold the panel."""
        self.name, self.value = "fake", value

    def load(self) -> object:
        """Return the panel."""
        return self.value


class Portal:
    """The portal with the jobs and runs panels, on a free port, over the fakes."""

    def __init__(self, root: Path, *, read_only: bool = False) -> None:
        """Write the project (bundle, run log, traces), build both panels and the app."""
        project = root / "demo-project"
        project.mkdir()
        (project / "databricks.yml").write_text("bundle:\n  name: demo\n", encoding="utf-8")
        write_log(project)
        (project / TRACES).mkdir(parents=True)
        (project / TRACES / "q7.json").write_text(json.dumps(TRACE), encoding="utf-8")
        self.fake = FakeJobs()
        jobs = Jobs(lambda _profile: SimpleNamespace(jobs=self.fake), sdk=True)
        runs = Runs(now=lambda: START + timedelta(hours=3))
        registry = Registry.load(builtins=(), plugins=[Point(jobs), Point(runs)])
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self.port = probe.getsockname()[1]
        self.url = f"http://127.0.0.1:{self.port}"
        self.session = Session(TOKEN)
        self.app = create_portal(
            registry, project=project, config=PortalConfig(profile="free", refresh_seconds=30),
            allowed_hosts=(f"127.0.0.1:{self.port}",), session=self.session,
            access=Access(local_author="ana@example.com"), read_only=read_only,
        )  # fmt: skip
        self.server = uvicorn.Server(uvicorn.Config(self.app, host="127.0.0.1", port=self.port, log_level="error"))
        self._thread = threading.Thread(target=self.server.run, daemon=True)

    def link(self) -> str:
        """Return a fresh one-use link."""
        return link(self.session, "127.0.0.1", self.port)

    def start(self) -> Portal:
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


@pytest.fixture(autouse=True)
def frozen_now(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pin the jobs source's clock to the fake runs' frame."""
    real = jobsource.JobsSource.__init__

    def init(self: Any, *args: Any, **kwargs: Any) -> None:  # noqa: ANN401
        kwargs.setdefault("now", lambda: NOW)
        real(self, *args, **kwargs)

    monkeypatch.setattr(jobsource.JobsSource, "__init__", init)


@pytest.fixture
def served(tmp_path: Path) -> Iterator[Portal]:
    """The portal over the fakes."""
    started = Portal(tmp_path).start()
    yield started
    started.stop()


@pytest.fixture
def portal(served: Portal) -> Portal:
    """Alias the portal as the ``portal`` the shared ``page`` fixture signs in to."""
    return served


def test_both_panels_are_in_engineering_with_their_state_words(page: Page) -> None:
    page.sign_in()
    assert [s.lower() for s in page.page.locator(".nav-group h2").all_inner_texts()] == ["engineering"]
    states = {
        a.get_attribute("data-panel"): a.locator("[data-state]").inner_text().split()[-1]
        for a in page.page.locator(".nav-group a").all()
    }
    assert states == {"jobs": "attention", "runs": "attention"}
    assert page.page.locator("[data-panel=jobs] .count").inner_text() == "1"
    assert page.page.locator("[data-panel=runs] .count").inner_text() == "2"
    assert page.console == []


def test_the_jobs_screen_shows_jobs_runs_schedules_failures_source_and_cli(page: Page) -> None:
    page.sign_in("#/jobs")
    page.page.wait_for_selector("[data-test=jobs-table]")
    assert page.page.locator("[data-test=profile]").inner_text() == "free"
    assert page.page.locator("[data-test=bundle]").inner_text() == "demo"
    rows = page.page.locator("[data-test=jobs-table] tbody tr")
    assert rows.count() == 2
    daily = page.page.locator("[data-job='1']")
    assert daily.locator("td").nth(1).inner_text().split()[-1] == "failed"
    assert daily.locator("[data-test=next-run]").inner_text() == "next 2026-03-05 09:30:00 UTC"
    assert "databricks jobs run-now 1 --profile free" in daily.inner_text()
    assert page.page.locator("[data-job='2'] [data-test=next-run]").inner_text() == "paused"
    failure = page.page.locator("[data-test=failures] tbody tr")
    assert failure.count() == 1
    assert "task clean failed" in failure.inner_text()
    assert "databricks jobs repair-run 11 --rerun-all-failed-tasks --profile free" in failure.inner_text()
    assert page.page.locator("[data-test=source]").inner_text() == "Databricks Jobs API"
    assert page.page.locator("[data-test=cli]").inner_text() == "databricks jobs list-runs --output json --profile free"
    for state in page.page.locator("[data-run-state]").all():  # every state is a word, never colour alone
        assert state.inner_text().split()[-1] == state.get_attribute("data-run-state")
    page.shot("portal-jobs")
    assert page.console == []


def test_the_runs_screen_draws_progress_timeline_and_critical_path(page: Page) -> None:
    page.sign_in("#/runs")
    page.page.wait_for_selector("[data-test=progress]")
    assert page.page.locator("[data-test=run-id]").inner_text() == "r3"
    assert page.page.locator("[data-test=done]").inner_text() == "1/2"
    assert "clean" in page.page.locator("[data-test=stuck]").inner_text()
    expect(page.page.locator("[data-test=timeline] canvas")).to_be_visible()
    assert "critical path clean." in str(page.page.locator("[data-test=timeline]").get_attribute("aria-label"))
    assert page.page.locator("[data-test=critical-path]").inner_text() == "◆ Critical path: clean"
    assert page.page.locator("[data-test=source]").inner_text().startswith(".bricksmith/runlog/events.jsonl")
    page.shot("portal-runs-current")
    assert page.console == []


def test_a_failed_run_is_chosen_and_its_tasks_filter_by_state_and_text(page: Page) -> None:
    page.sign_in("#/runs")
    page.page.wait_for_selector("[data-test=run-picker]")
    page.page.select_option("[data-test=run-picker]", "r2")
    page.page.wait_for_url("**/#/runs/r2")
    expect(page.page.locator("[data-test=run-id]")).to_have_text("r2")
    assert page.page.locator("[data-test=failed]").inner_text() == "failed: 1"
    assert page.page.locator("[data-test=blocked]").inner_text() == "blocked: 1"
    assert page.page.locator("[data-test=critical-path]").inner_text() == "◆ Critical path: clean → report"
    tasks = page.page.locator("[data-test=tasks] tbody tr")
    assert tasks.count() == 3
    clean = page.page.locator("[data-task=clean]")
    assert "◆" in clean.inner_text()
    assert "bad rows" in clean.inner_text()
    assert "report" in clean.locator("td").nth(7).inner_text()
    page.page.select_option("[data-test=state-filter]", "failed")
    expect(tasks).to_have_count(1)
    assert page.page.locator("[data-test=shown]").inner_text() == "1 of 3 tasks"
    page.page.select_option("[data-test=state-filter]", "")
    page.page.fill("[data-test=text-filter]", "rep")
    expect(tasks).to_have_count(1)
    assert tasks.first.get_attribute("data-task") == "report"
    page.shot("portal-runs-failed")
    assert page.console == []


def test_a_trace_file_run_opens_by_route(page: Page) -> None:
    page.sign_in("#/runs/q7")
    expect(page.page.locator("[data-test=run-id]")).to_have_text("q7")
    assert page.page.locator("[data-test=done]").inner_text() == "2/2"
    assert page.page.locator("[data-task=a] td").nth(1).inner_text() == "ingest"
    expect(page.page.locator("[data-test=timeline] canvas")).to_be_visible()
    assert page.console == []
