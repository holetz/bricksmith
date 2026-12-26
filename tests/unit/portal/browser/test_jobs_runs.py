"""The jobs and runs screens in Chromium, offline: the real portal over a fake Jobs API, a run log and traces."""

from __future__ import annotations

import json
import re
import socket
import threading
from datetime import timedelta
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast

import pytest
from playwright.sync_api import expect

from bricksmith.app.access import Access
from bricksmith.context import ExecutionContext
from bricksmith.ops.events import RUN_FINISHED
from bricksmith.ops.runlog import DEFAULT_PATH, RunLogSink
from bricksmith.portal import jobsource
from bricksmith.portal.config import PortalConfig
from bricksmith.portal.panels.costs import Costs
from bricksmith.portal.panels.home import PANEL as HOME
from bricksmith.portal.panels.jobs import Jobs
from bricksmith.portal.panels.runs import TRACES, Runs
from bricksmith.portal.registry import Registry
from bricksmith.portal.server import create_portal
from bricksmith.portal.session import Session, link
from bricksmith.runner import InMemoryTableIO
from bricksmith.runner.execute import run_plan
from tests.fixtures.portal_browser import Page, new_context
from tests.unit.portal.browser.harness import serve
from tests.unit.portal.test_portal_costs import DAILY, FakeSql
from tests.unit.portal.test_portal_jobsource import NOW, NS, job, run
from tests.unit.portal.test_portal_jobsource import Jobs as FakeJobs
from tests.unit.portal.test_portal_runplan import (
    FULL,
    HARVEST,
    SOAK,
    SPROUT,
    TASKS,
    WEIGH,
    began,
    ended,
    log_run,
    part_run,
    plan_of,
    two_workers,
    write_tasks,
)
from tests.unit.portal.test_portal_runs import START, TRACE, write_log

uvicorn = pytest.importorskip("uvicorn")

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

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

    def __init__(self, root: Path, *, read_only: bool = False, costs: Costs | None = None) -> None:
        """Write the project (bundle, run log, traces), build both panels and the app."""
        project = self.project = root / "demo-project"
        project.mkdir()
        (project / "databricks.yml").write_text("bundle:\n  name: demo\n", encoding="utf-8")
        write_log(project)
        (project / TRACES).mkdir(parents=True)
        (project / TRACES / "q7.json").write_text(json.dumps(TRACE), encoding="utf-8")
        self.fake = FakeJobs()
        jobs = Jobs(lambda _profile: SimpleNamespace(jobs=self.fake), sdk=True)
        runs = Runs(now=lambda: START + timedelta(hours=3))
        panels = [HOME, jobs, runs, *([costs] if costs else [])]
        registry = Registry.load(builtins=(), plugins=[Point(panel) for panel in panels])
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self.port = probe.getsockname()[1]
        self.url = f"http://127.0.0.1:{self.port}"
        self.session = Session(TOKEN)
        self.app = create_portal(
            registry, project=project, config=PortalConfig(profile="free", warehouse="wh1", refresh_seconds=30),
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
        serve(self.server, self._thread)
        return self

    def stop(self) -> None:
        """Stop serving."""
        self.server.should_exit = True
        self._thread.join(timeout=10)


@pytest.fixture(autouse=True)
def jobs_runs_frozen_now(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pin the jobs source's clock to the fake runs' frame."""
    real = jobsource.JobsSource.__init__

    def init(self: Any, *args: Any, **kwargs: Any) -> None:  # noqa: ANN401
        kwargs.setdefault("now", lambda: NOW)
        real(self, *args, **kwargs)

    monkeypatch.setattr(jobsource.JobsSource, "__init__", init)


@pytest.fixture(autouse=True)
def _jobs_runs_profile(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """One profile, ``free``, on this machine."""
    (tmp_path / "databrickscfg").write_text("[free]\n", encoding="utf-8")
    monkeypatch.setenv("DATABRICKS_CONFIG_FILE", str(tmp_path / "databrickscfg"))


@pytest.fixture
def jobs_runs_served(tmp_path: Path) -> Iterator[Portal]:
    """The portal over the fakes."""
    started = Portal(tmp_path).start()
    yield started
    started.stop()


PORTAL_FIXTURE = "jobs_runs_portal"  # the portal the shared ``page`` fixture signs in to


@pytest.fixture
def jobs_runs_portal(jobs_runs_served: Portal) -> Portal:
    """Alias the portal as the ``portal`` the shared ``page`` fixture signs in to."""
    return jobs_runs_served


def test_both_panels_are_in_engineering_with_their_state_words(page: Page) -> None:
    page.sign_in()
    expect(page.page.locator(".nav-group h2")).to_have_text(["overview", "engineering"], ignore_case=True)
    # Home says the heaviest state of its panels, in the navigation as in its footer
    page.expect_nav_states({"home": "attention", "jobs": "attention", "runs": "attention"})
    expect(page.page.locator("[data-panel=jobs] .count")).to_have_text("1", use_inner_text=True)
    expect(page.page.locator("[data-panel=runs] .count")).to_have_text("2", use_inner_text=True)
    assert page.console == []


def test_the_jobs_screen_shows_jobs_runs_schedules_failures_source_and_cli(page: Page) -> None:
    page.sign_in("#/jobs")
    page.page.wait_for_selector("[data-test=jobs-table]")
    expect(page.page.locator("[data-test=profile]")).to_have_text("free", use_inner_text=True)
    expect(page.page.locator("[data-test=bundle]")).to_have_text("demo", use_inner_text=True)
    rows = page.page.locator("[data-test=jobs-table] tbody tr")
    expect(rows).to_have_count(2)
    daily = page.page.locator("[data-job='1']")
    assert daily.locator("td").nth(1).inner_text().split()[-1] == "failed"
    expect(daily.locator("[data-test=next-run]")).to_have_text("2026-03-05 09:30 UTC", use_inner_text=True)
    words = re.compile(r"recent runs?, oldest first: .*failed")
    expect(daily.locator("svg.bars")).to_have_attribute("aria-label", words)
    expect(page.page.locator("[data-job='2'] [data-test=next-run]")).to_have_text("paused", use_inner_text=True)
    detail = page.page.locator("[data-test=detail]")  # the job with a failure of the last day is chosen first
    expect(detail).to_have_attribute("data-detail", "1")
    expect(detail.locator("[data-test=command]")).to_have_text("databricks jobs run-now 1 --profile free")
    failure = detail.locator("[data-run='11']")
    expect(failure).to_contain_text("task clean failed", use_inner_text=True)
    expect(failure).to_contain_text(
        "databricks jobs repair-run 11 --rerun-all-failed-tasks --profile free", use_inner_text=True
    )
    chips = page.page.locator("[data-test=filter]")
    chips.locator("[data-value=paused]").click()
    expect(rows).to_have_count(1)
    expect(detail).to_have_attribute("data-detail", "2")
    chips.locator("[data-value=all]").click()
    page.page.locator("[data-job='2'] .row-pick").click()
    expect(detail.locator("h2")).to_have_text("Hourly refresh")
    expect(page.page.locator("[data-test=source]")).to_have_text("Databricks Jobs API", use_inner_text=True)
    expect(page.page.locator("[data-test=cli]")).to_have_text(
        "databricks jobs list-runs --output json --profile free", use_inner_text=True
    )
    for state in page.page.locator("[data-run-state]").all():  # every state is a word, never colour alone
        assert state.inner_text().split()[-1] == state.get_attribute("data-run-state")
    page.shot("portal-jobs")
    assert page.console == []


def test_one_failed_run_is_one_entry_wherever_it_is_listed(page: Page) -> None:
    page.sign_in()
    for listing in ("queue", "failures"):
        entries = page.page.locator(f"[data-test={listing}] [data-item]", has_text="Daily load failed")
        expect(entries).to_have_count(1)
        expect(entries).to_have_attribute("data-item", "run-11")
    page.page.goto(f"{page.portal.url}/#/jobs")
    runs = page.page.locator("[data-test=detail] [data-test=runs]")
    expect(runs.locator("[data-run]")).to_have_count(2)
    expect(runs.locator("[data-run-state=failed]")).to_have_count(1)
    expect(runs.locator("[data-run='11'] [data-run-state=failed]")).to_have_count(1)
    expect(runs.locator("[data-test=diagnose]")).to_have_count(1)
    assert page.console == []


def test_a_run_with_no_duration_is_a_mark_that_is_not_a_bar(page: Page, jobs_runs_served: Portal) -> None:
    newest = jobs_runs_served.fake.runs[2][0]
    newest.end_time = 0  # a run still going has no end, so no duration
    page.sign_in("#/jobs")
    bars = page.page.locator("[data-job='2'] svg.bars")
    expect(bars.locator("circle[data-no-duration]")).to_have_count(1)
    expect(bars.locator("rect")).to_have_count(len(jobs_runs_served.fake.runs[2]) - 1)
    expect(page.page.locator("[data-test=jobs] .table-foot")).to_contain_text("ring", use_inner_text=True)
    assert page.console == []


@pytest.mark.parametrize("width", [980, 1440])
def test_the_closed_run_picker_shows_its_whole_label(page: Page, width: int) -> None:
    page.page.set_viewport_size({"width": width, "height": 900})
    page.sign_in("#/runs/q7")  # a trace file's run has the longest label
    expect(page.page.locator("[data-test=run-picker]")).to_have_value("q7")
    spare = page.page.locator("[data-test=run-picker]").evaluate(
        """(select) => {
          const style = getComputedStyle(select);
          const pen = document.createElement("canvas").getContext("2d");
          pen.font = `${style.fontWeight} ${style.fontSize} ${style.fontFamily}`;
          const arrow = 20;  // Chromium's drop-down arrow sits inside the content box
          return select.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight) - arrow
            - pen.measureText(select.options[select.selectedIndex].text).width;
        }"""
    )
    assert spare >= 0


def test_the_planned_duration_says_where_it_comes_from(page: Page) -> None:
    page.sign_in("#/runs/r2")
    foot = page.page.locator("[data-test=runs] .table-foot")
    expect(foot).to_have_text(
        "Planned duration: the task's last earlier success, else its duration in this run, else one minute.",
        use_inner_text=True,
    )
    page.page.goto(f"{page.portal.url}/#/runs/q7")
    expect(foot).to_have_text("Planned duration: the trace file's, else one minute.", use_inner_text=True)
    assert page.console == []


def test_blocked_tasks_are_not_counted_as_run(page: Page) -> None:
    page.sign_in("#/runs/r2")
    head = page.page.locator("[data-test=progress]")
    expect(head).to_contain_text("2 of 3 tasks ran · 1 failed · 1 blocked", use_inner_text=True)
    expect(head).not_to_contain_text("finished")
    option = page.page.locator("[data-test=run-picker] option[value=r2]")
    expect(option).to_have_text("r2 · failed · 3 tasks · 1 failed · 1 blocked · run log")
    mark = page.page.locator("[data-test=tasks] [data-task-state=blocked] [aria-hidden]")
    expect(mark).to_have_text("■")  # a plain glyph in the text colour, as the other screens mark blocked


def test_home_and_the_runs_screen_give_the_same_figures_for_the_same_run(page: Page, jobs_runs_served: Portal) -> None:
    states = ("succeeded", "failed", "blocked", "skipped", "not-run")
    tasks = [{"id": f"t{n}", "planned_seconds": 60, "state": state} for n, state in enumerate(states)]
    trace = {"run_id": "m9", "started": (START + timedelta(hours=2)).isoformat(), "tasks": tasks}
    (jobs_runs_served.project / TRACES / "m9.json").write_text(json.dumps(trace), encoding="utf-8")
    same = "2 of 5 tasks ran · 1 failed · 1 blocked"
    page.sign_in("#/home")
    expect(page.page.locator("[data-card=runs]")).to_contain_text(f"latest m9: failed · {same}")
    page.page.goto(f"{page.portal.url}/#/runs")
    expect(page.page.locator("[data-test=run-id]")).to_have_text("m9")
    expect(page.page.locator("[data-test=progress]")).to_contain_text(f"{same} · 1 skipped · 1 not run")
    option = page.page.locator("[data-test=run-picker] option[value=m9]")
    expect(option).to_contain_text("5 tasks · 1 failed · 1 blocked · 1 skipped · 1 not run")
    page.shot("runs-mixed")
    assert page.console == []


#: The colour at the middle of one actual bar against a token, both as the browser paints them.
BAR_IS = """([at, row, token]) => {
  const host = document.querySelector("[data-test=timeline]");
  const [x, y] = window.echarts.getInstanceByDom(host).convertToPixel({ xAxisIndex: 0, yAxisIndex: 0 }, [at, row]);
  const canvas = host.querySelector("canvas");
  const scale = canvas.width / host.clientWidth;
  const seen = canvas.getContext("2d").getImageData(Math.round(x * scale), Math.round(y * scale), 1, 1).data;
  const probe = document.body.appendChild(document.createElement("i"));
  probe.style.color = `var(${token})`;
  const wanted = getComputedStyle(probe).color.match(/\\d+/g).map(Number);
  probe.remove();
  return wanted.slice(0, 3).every((value, i) => Math.abs(value - seen[i]) <= 2);
}"""


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_the_actual_bars_take_the_fill_tokens_and_say_their_state(page: Page, theme: str) -> None:
    page.sign_in("#/runs/r2")
    page.page.wait_for_selector("[data-test=timeline] canvas")
    page.page.evaluate("(t) => document.documentElement.setAttribute('data-theme', t)", theme)
    page.page.wait_for_function(BAR_IS, arg=[45, 0, "--fill-ok"])
    page.page.wait_for_function(BAR_IS, arg=[107, 1, "--fill-critical"])
    label = str(page.page.locator("[data-test=timeline]").get_attribute("aria-label"))
    assert "load succeeded, clean failed, report blocked" in label


def test_the_runs_screen_draws_progress_timeline_and_critical_path(page: Page) -> None:
    page.sign_in("#/runs")
    page.page.wait_for_selector("[data-test=progress]")
    expect(page.page.locator("[data-test=run-id]")).to_have_text("r3", use_inner_text=True)
    expect(page.page.locator("[data-test=done]")).to_have_text("1 of 2", use_inner_text=True)
    expect(page.page.locator("[data-test=stuck]")).to_contain_text("clean", use_inner_text=True)
    expect(page.page.locator("[data-test=timeline] canvas")).to_be_visible()
    expect(page.page.locator("[data-test=critical-path]")).to_contain_text(
        "Critical path and planned starts not known: no plan was saved for this run, "
        "and the local plan could not be built"
    )
    label = str(page.page.locator("[data-test=timeline]").get_attribute("aria-label"))
    assert "critical path not known." in label
    expect(page.page.locator("[data-test=source]")).to_have_text(
        re.compile(r"^\.bricksmith/runlog/events\.jsonl"), use_inner_text=True
    )
    page.shot("portal-runs-current")
    assert page.console == []


def test_a_failed_run_is_chosen_and_its_tasks_filter_by_state_and_text(page: Page) -> None:
    page.sign_in("#/runs")
    page.page.wait_for_selector("[data-test=run-picker]")
    page.page.select_option("[data-test=run-picker]", "r2")
    page.page.wait_for_url("**/#/runs/r2")
    expect(page.page.locator("[data-test=run-id]")).to_have_text("r2")
    expect(page.page.locator("[data-test=count-failed] .kpi-value")).to_have_text("1")
    expect(page.page.locator("[data-test=count-blocked] .kpi-value")).to_have_text("1")
    tasks = page.page.locator("[data-test=tasks] tbody tr")
    expect(tasks).to_have_count(3)
    expect(page.page.locator("[data-test=tasks]")).not_to_contain_text("◆")  # no plan proves the path of this run
    detail = page.page.locator("[data-test=task-detail]")  # the failed task is chosen first
    expect(detail.locator("h2")).to_have_text("clean")
    expect(detail.locator("[data-test=task-error]")).to_contain_text("bad rows", use_inner_text=True)
    expect(detail.locator("[data-test=stopped]")).to_have_text("report", use_inner_text=True)
    expect(detail.locator("[data-test=releases]")).to_have_text("at least report")  # the log shows only what it stopped
    expect(page.page.locator("[data-test=tasks] th.col-size")).to_have_count(0)  # no plan, no class and weight
    page.page.locator("[data-task=report] .row-pick").click()
    expect(detail.locator("h2")).to_have_text("report")
    page.page.select_option("[data-test=state-filter]", "failed")
    expect(tasks).to_have_count(1)
    expect(page.page.locator("[data-test=shown]")).to_have_text("1 of 3 tasks", use_inner_text=True)
    page.page.select_option("[data-test=state-filter]", "")
    page.page.fill("[data-test=text-filter]", "rep")
    expect(tasks).to_have_count(1)
    expect(tasks.first).to_have_attribute("data-task", "report")
    page.shot("portal-runs-failed")
    assert page.console == []


def test_a_trace_file_run_opens_by_route(page: Page) -> None:
    page.sign_in("#/runs/q7")
    expect(page.page.locator("[data-test=run-id]")).to_have_text("q7")
    expect(page.page.locator("[data-test=done]")).to_have_text("2 of 2", use_inner_text=True)
    expect(page.page.locator("[data-task=a] [data-test=lane]")).to_have_text("ingest", use_inner_text=True)
    expect(page.page.locator("[data-test=timeline] canvas")).to_be_visible()
    assert page.console == []


def test_a_failure_behind_the_runs_shown_is_listed_with_its_actions(page: Page, jobs_runs_served: Portal) -> None:
    later = [run(90 - n, 1, "TERMINATED", "SUCCESS", n + 1) for n in range(6)]
    jobs_runs_served.fake.runs[1] = [*later, run(50, 1, "TERMINATED", "FAILED", 20, message="frost on the lines")]
    page.sign_in("#/jobs")
    detail = page.page.locator("[data-test=detail]")
    expect(detail).to_have_attribute("data-detail", "1")  # the job that failed is still chosen first
    expect(detail.locator("[data-test=runs] [data-run]")).to_have_count(5)
    older = detail.locator("[data-test=older-failures]")
    expect(older.locator("[data-run='50']")).to_contain_text("frost on the lines", use_inner_text=True)
    expect(older.locator("[data-test=repair]")).to_have_count(1)
    expect(page.page.locator("[data-test=filter] [data-value=failed]")).to_have_text("Failed in 24 h · 1")
    expect(page.page.locator("[data-test=partial]")).to_have_count(0)
    page.shot("jobs-older-failure")
    assert page.console == []


def test_a_window_that_was_not_covered_is_said_and_never_ok(page: Page, jobs_runs_served: Portal) -> None:
    jobs_runs_served.fake.runs[1] = [run(900 - n, 1, "TERMINATED", "SUCCESS", n * 0.1) for n in range(200)]
    jobs_runs_served.fake.runs[2] = [run(20, 2, "TERMINATED", "SUCCESS", 3)]
    page.sign_in("#/jobs")
    said = page.page.locator("[data-test=partial]")
    expect(said).to_contain_text("behind the newest 100 runs of Daily load", use_inner_text=True)
    failed = page.page.locator("[data-test=filter] [data-value=failed]")
    expect(failed).to_have_text("Failed in 24 h")  # a floor of none is left out
    failed.click()
    expect(page.page.locator("[data-test=jobs-table]")).to_contain_text("No failure among the runs that were read.")
    expect(page.page.locator("[data-panel=jobs] .sr-only[data-state]")).to_have_text("unknown")
    page.page.goto(f"{page.portal.url}/#/home")
    expect(page.page.locator("[data-item=unread-runs]").first).to_contain_text(
        "not every run of the last 24 h was read"
    )
    assert page.console == []


def test_a_capped_job_list_leaves_no_count_looking_exact(
    page: Page, jobs_runs_served: Portal, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("bricksmith.portal.panels.jobs.bundle_name", lambda _project: None)
    fake = jobs_runs_served.fake
    fake.jobs = [job(n, f"Bed {n:02}", None) for n in range(1, 60)]
    fake.runs = {n: [run(n, n, "TERMINATED", "SUCCESS", 2)] for n in range(1, 60)}
    page.sign_in("#/jobs")
    expect(page.page.locator("[data-test=partial]")).to_have_text(
        "Not every run of the last 24 h was read: only the first 50 jobs are listed."
        " A count is a floor, and a count of none is left out."
    )
    expect(page.page.locator("[data-test=filter] button")).to_have_text(
        ["All · at least 50", "Failed in 24 h", "Running", "Scheduled", "Paused"]
    )
    expect(page.page.locator("[data-test=jobs] .page-title p")).to_contain_text("The first 50 jobs")
    page.page.locator("[data-test=filter] [data-value=running]").click()
    expect(page.page.locator("[data-test=jobs-table]")).to_contain_text("No listed job matches this filter.")
    page.shot("jobs-capped")
    assert page.console == []


@pytest.mark.parametrize(
    "queue", [{"queue": NS(enabled=True)}, {"queue": NS(enabled=False)}, {}, {"queue": NS(enabled=None)}],
    ids=["on", "off", "no-queue", "no-enabled"],
)  # fmt: skip
def test_the_screen_says_when_a_timeout_would_settle_a_job_and_reads_it_whole_with_one(
    page: Page, jobs_runs_served: Portal, queue: dict[str, object]
) -> None:
    settings = jobs_runs_served.fake.jobs[0].settings
    vars(settings).update(queue, max_concurrent_runs=3)
    off = getattr(queue.get("queue"), "enabled", None) is False
    oldest = 24 + (0 if off else 48) + 1.1  # hours: just past the window, the wait in the queue and an hour's timeout
    runs = [run(900 - n, 1, "TERMINATED", "SUCCESS", n * 0.1) for n in range(99)]
    jobs_runs_served.fake.runs[1] = [*runs, run(700, 1, "TERMINATED", "SUCCESS", oldest)]
    page.sign_in("#/jobs")
    said = page.page.locator("[data-test=partial]")
    expect(said).to_contain_text(
        "A short enough timeout would settle it for Daily load, with none declared.", use_inner_text=True
    )
    page.shot("jobs-timeout-would-settle")
    settings.timeout_seconds = 3600
    page.page.locator("[data-test=refresh]").click()
    expect(said).to_have_count(0)
    expect(page.page.locator("[data-test=jobs-table]")).to_be_visible()
    assert page.console == []


def test_the_address_names_the_job_and_a_pick_writes_it(page: Page) -> None:
    page.sign_in("#/jobs/2")  # not the job that failed, which the bare address chooses
    detail = page.page.locator("[data-test=detail]")
    expect(detail).to_have_attribute("data-detail", "2")
    expect(page.page.locator("[data-test=no-such-job]")).to_have_count(0)
    page.shot("jobs-addressed")
    row = page.page.locator("[data-test=jobs-table] [data-job='1'] .row-pick")
    row.click()
    expect(detail).to_have_attribute("data-detail", "1")
    expect(page.page).to_have_url(re.compile(r"#/jobs/1$"))
    expect(row).to_be_focused()  # a pick does not take the person to the top of the screen
    page.page.goto(f"{page.portal.url}/#/jobs/2")
    expect(detail).to_have_attribute("data-detail", "2")
    page.page.locator("[data-test=filter] [data-value=failed]").click()  # job 2 has not failed: its name is let go
    expect(detail).to_have_attribute("data-detail", "1")
    expect(page.page).to_have_url(re.compile(r"#/jobs$"))
    page.page.goto(f"{page.portal.url}/#/jobs")
    assert page.console == []


@pytest.mark.parametrize(
    ("part", "named"),
    [
        ("999", "Job 999"),
        ("0001", "Job 0001"),
        ("1" * 20, "Job " + "1" * 20),
        ("1" * 400, "The job named in this address"),
        ("-1", "The job named in this address"),
        ("%3Cimg%20src%3Dx%3E", "The job named in this address"),
        ("%E0%A4%A", "The job named in this address"),
        ("%", "The job named in this address"),
        ("%ED%A0%80", "The job named in this address"),
    ],
    ids=["unknown", "leading-zeros", "twenty-digits", "huge", "negative", "markup", "cut-escape", "percent", "half"],
)
def test_an_address_that_names_no_listed_job_says_so_and_chooses_none(page: Page, part: str, named: str) -> None:
    page.sign_in(f"#/jobs/{part}")
    said = page.page.locator("[data-test=no-such-job]")
    expect(said).to_have_text(f"{named} is not in the list of jobs that was read. No job is selected.")
    expect(page.page.locator("[data-test=detail]")).to_have_count(0)
    expect(page.page.locator("[data-test=run-selected]")).to_have_count(0)
    expect(page.page.locator("[data-test=jobs-table] [data-job]")).to_have_count(2)
    if part in ("999", "%E0%A4%A"):
        page.shot("jobs-no-such-job")
    assert page.console == []


def test_an_id_past_what_a_page_counts_exactly_is_the_job_it_names(page: Page, jobs_runs_served: Portal) -> None:
    fake = jobs_runs_served.fake
    near, far = 2**53, 2**53 + 1  # the same number to a page
    fake.jobs = [job(near, "Bed near", "demo"), job(far, "Bed far", "demo")]
    fake.runs = {near: [], far: []}
    page.sign_in(f"#/jobs/{far}")
    expect(page.page.locator("[data-test=detail] h2")).to_have_text("Bed far")
    assert page.console == []


def test_a_job_that_is_not_among_the_first_listed_is_not_said_to_be_gone(
    page: Page, jobs_runs_served: Portal, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("bricksmith.portal.panels.jobs.bundle_name", lambda _project: None)
    fake = jobs_runs_served.fake
    fake.jobs = [job(n, f"Bed {n:02}", None) for n in range(1, 60)]
    fake.runs = {n: [] for n in range(1, 60)}
    page.sign_in("#/jobs/55")
    expect(page.page.locator("[data-test=no-such-job]")).to_have_text(
        "Job 55 is not among the first 50 jobs listed. No job is selected."
    )
    assert page.console == []


@pytest.mark.parametrize("part", ["1", "999"])
def test_an_address_under_a_read_that_failed_or_found_nothing_claims_only_what_was_read(
    page: Page, jobs_runs_served: Portal, part: str
) -> None:
    fake, listed = jobs_runs_served.fake, jobs_runs_served.fake.list

    def refused(**_: object) -> None:
        msg = "not today"
        raise RuntimeError(msg)

    fake.list = refused  # pyright: ignore[reportAttributeAccessIssue]
    page.sign_in(f"#/jobs/{part}")
    said = page.page.locator("[data-test=no-such-job]")
    expect(page.page.locator("[data-test=screen]")).to_contain_text("RuntimeError")
    expect(said).to_have_count(0)  # nothing was read: the job is not said to be missing
    fake.list, fake.jobs = listed, []
    page.page.locator("[data-test=refresh]").click()
    expect(page.page.locator("[data-test=no-jobs]")).to_be_visible()
    expect(said).to_contain_text(f"Job {part} is not in the list of jobs that was read.")
    fake.list = refused  # pyright: ignore[reportAttributeAccessIssue]
    page.page.locator("[data-test=refresh]").click()
    expect(page.page.locator("[data-test=jobs]")).to_contain_text("out of date")
    expect(said).to_contain_text(f"Job {part} is not in the list of jobs that was read.")


def test_a_job_with_no_run_kept_does_not_claim_it_never_ran(page: Page, jobs_runs_served: Portal) -> None:
    jobs_runs_served.fake.runs = {1: [], 2: []}
    page.sign_in("#/jobs")
    detail = page.page.locator("[data-test=detail]")
    expect(detail.locator("[data-test=no-run]")).to_have_text("No run in the period the platform keeps.")
    expect(page.page.locator("[data-test=jobs]")).not_to_contain_text(re.compile("never|not run yet"))
    page.shot("jobs-no-run")


@pytest.mark.parametrize(("route", "read"), [("#/jobs", "jobs/jobs"), ("#/runs", "runs/runs"), ("#/runs", "runs/run")])
def test_a_refresh_that_fails_says_the_figures_are_old(page: Page, route: str, read: str) -> None:
    page.sign_in(route)
    table = page.page.locator("[data-test=jobs-table], [data-test=tasks]")
    expect(table).to_be_visible()
    page.page.route(f"**/api/panels/{read}", lambda r: r.fulfill(status=503, json={"error": "source down"}))
    page.page.click("[data-test=refresh]")
    behind = page.page.locator("[data-test=behind]")
    expect(behind).to_contain_text("may be out of date")
    expect(table).to_be_visible()
    page.shot(f"behind-{read.replace('/', '-')}")
    page.page.unroute(f"**/api/panels/{read}")
    behind.locator("button").click()
    expect(behind).to_have_count(0)


def test_a_line_of_the_log_that_could_not_be_read_is_said(page: Page, jobs_runs_served: Portal) -> None:
    log = jobs_runs_served.project / ".bricksmith" / "runlog" / "events.jsonl"
    whole = log.read_text(encoding="utf-8")
    log.write_text("not an event\n", encoding="utf-8")
    for trace in (jobs_runs_served.project / TRACES).glob("*.json"):
        trace.unlink()
    page.sign_in("#/runs")
    said = page.page.locator("[data-test=skipped]")
    expect(said).to_contain_text("1 line of the run log could not be read")
    expect(page.page.locator("[data-test=runs]")).not_to_contain_text("No run recorded yet")
    log.write_text(whole + "not an event\n", encoding="utf-8")
    page.page.click("[data-test=refresh]")
    expect(page.page.locator("[data-test=run-id]")).to_have_text("r3")
    expect(said).to_be_visible()
    page.shot("runs-skipped")
    assert page.console == []


#: Whether the critical-path mark and the first letter of the task's name are painted on one line.
SAME_LINE = """(row) => {
  const at = (node) => {
    const range = document.createRange();
    range.setStart(node, 0);
    range.setEnd(node, 1);
    return range.getBoundingClientRect();
  };
  const button = row.querySelector(".row-pick");
  const texts = [];
  const walk = document.createTreeWalker(button, NodeFilter.SHOW_TEXT);
  while (walk.nextNode()) if (walk.currentNode.data.trim()) texts.push(walk.currentNode);
  return [texts[0].data[0], Math.abs(at(texts[0]).top - at(texts[1]).top)];
}"""


@pytest.mark.parametrize("width", [980, 1440])
def test_a_very_long_task_name_keeps_its_critical_path_mark(page: Page, jobs_runs_served: Portal, width: int) -> None:
    name = "greenhouse_" + "irrigationschedule" * 12
    task = {"id": name, "planned_seconds": 60, "actual_start": 0, "actual_end": 50, "state": "succeeded"}
    trace = {"run_id": "long", "started": START.isoformat(), "tasks": [task]}
    (jobs_runs_served.project / TRACES / "long.json").write_text(json.dumps(trace), encoding="utf-8")
    page.page.set_viewport_size({"width": width, "height": 900})
    page.sign_in("#/runs/long")
    row = page.page.locator("[data-test=tasks] tbody tr")
    expect(row).to_have_count(1)
    mark, apart = row.evaluate(SAME_LINE)
    assert mark == "◆"
    assert apart < 4
    page.shot(f"runs-long-name-{width}")


def test_the_path_of_a_run_comes_from_the_plan_it_had(page: Page, jobs_runs_served: Portal) -> None:
    project = jobs_runs_served.project
    write_tasks(project)
    log_run(project, "g1", plan_of(project).fingerprint, FULL, start=START)
    page.sign_in("#/runs/g1")
    path = page.page.locator("[data-test=critical-path]")
    expect(path).to_have_text(f"◆ Critical path: {SOAK} → {WEIGH}")
    expect(page.page.locator(f"[data-task='{WEIGH}']")).to_contain_text("◆")
    expect(page.page.locator(f"[data-task='{SPROUT}']")).not_to_contain_text("◆")
    page.page.locator(f"[data-task='{HARVEST}'] .row-pick").click()
    detail = page.page.locator("[data-test=task-detail]")
    expect(detail).to_contain_text("2m 30s after the run")
    expect(detail.locator("[data-test=depends]")).to_have_text(SPROUT)
    expect(detail.locator("[data-test=releases]")).to_have_text("—")
    page.page.locator(f"[data-task='{SOAK}'] .row-pick").click()  # the first task of the chain
    expect(detail.locator("[data-test=depends]")).to_have_text("—")
    expect(detail.locator("[data-test=releases]")).to_have_text(f"{SPROUT}, {WEIGH}")
    expect(detail.locator("[data-test=stopped]")).to_have_count(0)  # nothing failed
    expect(page.page.locator(f"[data-task='{SPROUT}'] td.col-size")).to_have_text("large · 3")
    page.shot("runs-path-known")
    assert page.console == []


def test_a_run_whose_plan_changed_says_that_its_path_is_not_known(page: Page, jobs_runs_served: Portal) -> None:
    project = jobs_runs_served.project
    file = write_tasks(project)
    mark = plan_of(project).fingerprint
    log_run(project, "g1", mark, [began(0, SOAK)], start=START + timedelta(hours=2, minutes=59))
    file.write_text(TASKS.replace('ctx.read("sprout")', 'ctx.read("weigh")'), encoding="utf-8")
    page.sign_in("#/runs/g1")
    path = page.page.locator("[data-test=critical-path]")
    expect(path).to_contain_text(
        "not known: no plan was saved for this run, and no plan of this project has this run's"
    )
    detail = page.page.locator("[data-test=task-detail]")
    expect(detail).to_contain_text("Planned startnot known")
    expect(detail.locator("[data-test=depends]")).to_have_text("not known")
    expect(detail.locator("[data-test=releases]")).to_have_text("not known")
    expect(page.page.locator("[data-test=timeline-legend]")).to_contain_text("planned duration, from the actual start")
    expect(page.page.locator("[data-test=count-pending] .kpi-value")).to_have_text("3")
    expect(page.page.locator("[data-test=runs] .table-foot")).to_contain_text("The log does not name 3 tasks still to")
    file.write_text(TASKS, encoding="utf-8")
    page.page.click("[data-test=refresh]")  # a person asks again, and the files are the run's again
    expect(path).to_contain_text(f"◆ Critical path: {SOAK} → {SPROUT} → {HARVEST}")
    expect(page.page.locator("[data-test=tasks] tbody tr")).to_have_count(4)
    assert page.console == []


def test_a_run_of_part_of_the_project_has_its_path(page: Page, jobs_runs_served: Portal) -> None:
    project = jobs_runs_served.project
    write_tasks(project)
    part_run(project, "part")
    page.sign_in("#/runs/part")
    expect(page.page.locator("[data-test=critical-path]")).to_have_text(f"◆ Critical path: {SOAK} → {SPROUT}")
    detail = page.page.locator("[data-test=task-detail]")
    page.page.locator(f"[data-task='{SOAK}'] .row-pick").click()
    expect(detail.locator("[data-test=releases]")).to_have_text(SPROUT)
    expect(detail.locator("[data-test=attempts]")).to_have_text("1")
    expect(detail.locator("[data-test=ran-on]")).to_have_text("not known")  # no worker recorded a startup
    page.shot("runs-part")
    assert page.console == []


def test_the_class_a_task_ran_on_and_the_attempts_of_a_damaged_log(page: Page, jobs_runs_served: Portal) -> None:
    project = jobs_runs_served.project
    write_tasks(project)
    log_run(project, "w1", plan_of(project).fingerprint, two_workers("shed-1", "shed-2"), start=START)
    page.sign_in("#/runs/w1")
    detail = page.page.locator("[data-test=task-detail]")
    page.page.locator(f"[data-task='{SOAK}'] .row-pick").click()
    expect(detail.locator("[data-test=ran-on]")).to_have_text("large")
    expect(detail.locator("[data-test=attempts]")).to_have_text("1")
    page.page.locator(f"[data-task='{WEIGH}'] .row-pick").click()
    expect(detail.locator("[data-test=ran-on]")).to_have_text("not known")  # its worker declared no class
    with (project / DEFAULT_PATH).open("a", encoding="utf-8") as stream:
        stream.write("torn{\n")
    page.page.click("[data-test=refresh]")
    expect(detail.locator("[data-test=attempts]")).to_have_text("at least 1")
    expect(page.page.locator(f"[data-task='{WEIGH}'] td.num").first).to_have_text("at least 1")
    assert page.console == []


@pytest.mark.parametrize("ended", [False, True])
def test_a_task_an_incomplete_log_never_names_says_why(page: Page, jobs_runs_served: Portal, *, ended: bool) -> None:
    project = jobs_runs_served.project
    write_tasks(project)
    steps = [began(0, SOAK)]
    if ended:
        steps.append((20, RUN_FINISHED, {"state": "abandoned"}))
    log_run(project, "g1", plan_of(project).fingerprint, steps, start=START + timedelta(hours=2, minutes=59))
    with (project / DEFAULT_PATH).open("a", encoding="utf-8") as stream:
        stream.write("torn{\n")
    page.sign_in("#/runs/g1")
    page.page.locator(f"[data-task='{WEIGH}'] .row-pick").click()
    why = "— the log may be missing lines"
    expect(page.page.locator("[data-test=task-detail] [data-test=attempts]")).to_have_text(why)
    expect(page.page.locator(f"[data-task='{WEIGH}'] td.num").first).to_have_text("—")
    expect(page.page.locator(f"[data-task='{SOAK}'] td.num").first).to_have_text("at least 1")


@pytest.mark.parametrize("torn", [False, True])
def test_the_class_a_task_ran_on_is_not_known_when_the_log_may_have_lost_its_start(
    page: Page, jobs_runs_served: Portal, *, torn: bool
) -> None:
    project = jobs_runs_served.project
    write_tasks(project)
    log_run(project, "g1", plan_of(project).fingerprint, [began(0, SOAK)], start=START + timedelta(hours=2, minutes=59))
    if torn:
        with (project / DEFAULT_PATH).open("a", encoding="utf-8") as stream:
            stream.write("torn{\n")
    page.sign_in("#/runs/g1")
    page.page.locator(f"[data-task='{WEIGH}'] .row-pick").click()
    detail = page.page.locator("[data-test=task-detail]")
    expect(detail.locator("[data-test=ran-on]")).to_have_text("not known" if torn else "—")
    page.shot(f"runs-never-named-{'torn' if torn else 'whole'}")


@pytest.mark.parametrize("torn", [False, True])
def test_what_a_failure_stopped_is_a_floor_when_the_log_may_be_incomplete(
    page: Page, jobs_runs_served: Portal, *, torn: bool
) -> None:
    project = jobs_runs_served.project
    write_tasks(project, TASKS.replace('ctx.write("sprout", ctx.read("soak"))', 'raise ValueError("no seed")'))
    run_plan(
        plan_of(project), project_root=project, execution=ExecutionContext("dev"), table_io=InMemoryTableIO(),
        events=RunLogSink.for_project(project), run_id="f1", revision="r1",
    )  # fmt: skip
    if torn:
        with (project / DEFAULT_PATH).open("a", encoding="utf-8") as stream:
            stream.write("torn{\n")
    page.sign_in("#/runs/f1")
    detail = page.page.locator("[data-test=task-detail]")  # the failed task is chosen first
    expect(detail.locator("h2")).to_have_text(SPROUT)
    expect(detail.locator("[data-test=stopped]")).to_have_text(f"at least {HARVEST}" if torn else HARVEST)
    page.shot(f"runs-stopped-{'torn' if torn else 'whole'}")
    page.page.locator(f"[data-task='{WEIGH}'] .row-pick").click()
    expect(detail.locator("h2")).to_have_text(WEIGH)
    expect(detail.locator("[data-test=stopped]")).to_have_count(0)  # it stopped nothing


def test_each_state_figure_carries_the_colour_of_its_bars(page: Page) -> None:
    page.sign_in("#/runs/r2")
    for state, fill in (("succeeded", "fill-ok"), ("failed", "fill-critical"), ("blocked", "fill-attention"),
                        ("running", "fill-accent"), ("pending", "fill-neutral")):  # fmt: skip
        tile = page.page.locator(f"[data-test=count-{state}]")
        expect(tile.locator(".kpi-mark rect")).to_have_attribute("class", fill)
        expect(tile.locator(".kpi-label")).to_have_text(state.capitalize())  # the word stays beside the mark
    assert page.console == []


@pytest.mark.parametrize(("width", "shown"), [(1440, True), (980, False)])
def test_class_and_weight_give_way_before_the_task_name(
    page: Page, jobs_runs_served: Portal, width: int, *, shown: bool
) -> None:
    project = jobs_runs_served.project
    write_tasks(project)
    log_run(project, "g1", plan_of(project).fingerprint, FULL, start=START)
    page.page.set_viewport_size({"width": width, "height": 900})
    page.sign_in("#/runs/g1")
    expect(page.page.locator("[data-test=critical-path]")).to_contain_text("◆ Critical path")
    cell = page.page.locator(f"[data-task='{SPROUT}'] td.col-size")
    (expect(cell).to_be_visible if shown else expect(cell).to_be_hidden)()
    name = page.page.locator(f"[data-task='{SPROUT}'] [data-test=task-name]")
    assert name.evaluate("e => e.getClientRects().length") == 1  # the name keeps one line
    page.shot(f"runs-columns-{width}")


def test_a_plan_read_that_fails_is_said_and_the_run_stays(page: Page, jobs_runs_served: Portal) -> None:
    project = jobs_runs_served.project
    write_tasks(project)
    log_run(project, "g1", plan_of(project).fingerprint, FULL, start=START)
    page.page.route("**/api/panels/runs/plan*", lambda r: r.fulfill(status=503, json={"error": "source down"}))
    page.sign_in("#/runs/g1")
    path = page.page.locator("[data-test=critical-path]")
    expect(path).to_have_text(
        "Critical path and planned starts not known: the local plan could not be read (source down)"
    )
    expect(page.page.locator("[data-test=tasks] tbody tr")).to_have_count(4)
    page.page.unroute("**/api/panels/runs/plan*")
    page.page.click("[data-test=refresh]")
    expect(path).to_have_text(f"◆ Critical path: {SOAK} → {WEIGH}")


def test_the_timeline_shows_a_lane_per_worker_and_the_plan_as_its_other_view(
    page: Page, jobs_runs_served: Portal
) -> None:
    project = jobs_runs_served.project
    write_tasks(project)
    log_run(project, "w1", plan_of(project).fingerprint, two_workers("shed-1", "shed-2"), start=START)
    page.sign_in("#/runs/w1")
    card = page.page.locator("[data-test=timeline-card]")
    expect(card.locator("h2")).to_have_text("Workers")
    lanes = card.locator("[data-lane]")
    expect(lanes).to_have_count(2)
    first, second = lanes.first, lanes.last
    expect(first.locator("[data-test=lane-class]")).to_have_text("large")
    expect(second.locator("[data-test=lane-class]")).to_have_text("class not recorded")
    expect(first.locator("[data-test=idle]")).to_have_text("40s")
    expect(first.locator("svg")).to_have_attribute(
        "aria-label",
        f"shed-1: {SOAK} succeeded, 5s to 1m 40s; {SPROUT} succeeded, 1m 50s to 2m 50s; "
        f"{HARVEST} succeeded, 3m 20s to 4m 0s",
    )
    expect(card.locator("[data-test=critical-path]")).to_contain_text("◆ Critical path")
    expect(card.locator("[data-test=no-lanes]")).to_have_count(0)
    page.shot("runs-workers")
    card.locator("[data-test=timeline-view] [data-value=plan]").click()
    expect(card.locator("h2")).to_have_text("Plan versus actual")
    expect(card.locator("[data-test=timeline] canvas")).to_be_visible()
    expect(lanes).to_have_count(0)
    page.page.click("[data-test=refresh]")
    expect(card.locator("h2")).to_have_text("Plan versus actual")  # a refresh keeps the view a person chose
    page.shot("runs-workers-plan")
    assert page.console == []


def test_one_worker_a_running_task_and_a_task_with_no_worker(page: Page, jobs_runs_served: Portal) -> None:
    steps = [
        began(0, "a", "shed-1"), ended(60, "a", 60.0), began(60, "b"), ended(80, "b", 20.0), began(90, "c", "shed-1"),
        began(95, "d", "shed-1"), began(400, "d", "shed-2"),
    ]  # fmt: skip
    log_run(jobs_runs_served.project, "w2", "", steps, start=START + timedelta(hours=2, minutes=50))
    page.sign_in("#/runs")
    card = page.page.locator("[data-test=timeline-card]")
    expect(card.locator("[data-lane]")).to_have_count(2)
    expect(card.locator("[data-test=unplaced]")).to_have_text(
        "1 task started with no worker in the log, so not every task is on a lane."
    )
    expect(card.locator("[data-test=timeline-legend]")).to_contain_text("taken over by another worker")
    expect(card.locator(".lane-axis")).to_contain_text("now")
    expect(card.locator("[data-lane='shed-1'] svg")).to_have_attribute(
        "aria-label", re.compile("c running, 1m 30s to now")
    )
    expect(card.locator("[data-test=critical-path]")).to_contain_text("the run log holds no plan fingerprint")
    expect(page.page.locator("[data-test=path-left]")).to_have_text("critical path left: not known")
    expect(card.locator("[data-lane='shed-1'] [data-test=idle]")).to_have_text(
        "not known"
    )  # taken over, and one unplaced
    page.shot("runs-workers-partial")
    assert page.console == []


@pytest.mark.parametrize(
    ("run_id", "why"),
    [
        ("r2", "The log does not name the worker of any task of this run, so there is no view by worker."),
        ("q7", "A trace file does not name the worker of a task, so there is no view by worker."),
        ("w0", "No task of this run has started, so there is no view by worker."),
    ],
)
def test_a_run_with_no_worker_offers_the_plan_only_and_says_why(
    page: Page, jobs_runs_served: Portal, run_id: str, why: str
) -> None:
    log_run(jobs_runs_served.project, "w0", "", [], start=START - timedelta(hours=9))
    page.sign_in(f"#/runs/{run_id}")
    card = page.page.locator("[data-test=timeline-card]")
    expect(card.locator("h2")).to_have_text("Plan versus actual")
    expect(card.locator("[data-test=no-lanes]")).to_have_text(why)
    expect(card.locator("[data-test=timeline-view]")).to_have_count(0)


def test_the_detail_says_the_size_and_the_origin_and_the_head_what_is_left(
    page: Page, jobs_runs_served: Portal
) -> None:
    project = jobs_runs_served.project
    write_tasks(project)
    mark = plan_of(project).fingerprint
    log_run(project, "g0", mark, [began(0, SOAK), ended(600, SOAK, 600.0)], start=START - timedelta(days=1))
    log_run(project, "g1", mark, [began(0, SOAK, "shed-1")], start=START + timedelta(hours=2, minutes=55))
    page.sign_in("#/runs/g1")
    left = page.page.locator("[data-test=path-left]")
    expect(left).to_have_text("critical path left: 7m 0s · 2 of its 3 tasks at the default of one minute")
    detail = page.page.locator("[data-test=task-detail]")
    expect(detail.locator("[data-test=planned-from]")).to_have_text("its last earlier success")
    expect(detail.locator("[data-test=weight]")).to_have_text("1")
    expect(detail.locator("[data-test=worker-class]")).to_have_text("default")
    page.page.locator(f"[data-task='{SPROUT}'] .row-pick").click()
    expect(detail.locator("[data-test=planned-from]")).to_have_text("the default of one minute: nobody has measured it")
    expect(detail.locator("[data-test=weight]")).to_have_text("3")
    expect(detail.locator("[data-test=worker-class]")).to_have_text("large")
    page.shot("runs-running")
    page.page.goto(f"{page.portal.url}/#/runs/r2")
    expect(detail.locator("[data-test=weight]")).to_have_text("not known: the plan of this run is not")
    expect(left).to_have_count(0)  # the run ended
    page.page.goto(f"{page.portal.url}/#/runs/q7")
    expect(detail.locator("[data-test=weight]")).to_have_text("not in a trace file")
    expect(detail.locator("[data-test=planned-from]")).to_have_text("the trace file")
    assert page.console == []


def test_what_is_left_is_a_floor_past_the_plan_and_counts_no_task_behind_a_failure(
    page: Page, jobs_runs_served: Portal
) -> None:
    folder = jobs_runs_served.project / TRACES
    slow = {"id": "slow", "planned_seconds": 60, "actual_start": 0, "state": "running"}
    after = {"id": "after", "depends_on": ["slow"], "planned_seconds": 120}
    broken = {"id": "broken", "planned_seconds": 60, "actual_start": 0, "actual_end": 5, "state": "failed"}
    behind = {"id": "behind", "depends_on": ["broken"], "planned_seconds": 900}
    started = (START + timedelta(hours=2, minutes=50)).isoformat()
    for name, tasks in (("t1", [slow, after, broken, behind]), ("t2", [slow])):
        trace = {"run_id": name, "started": started, "state": "running", "tasks": tasks}
        (folder / f"{name}.json").write_text(json.dumps(trace), encoding="utf-8")
    page.sign_in("#/runs/t1")
    left = page.page.locator("[data-test=path-left]")
    expect(left).to_have_text("critical path left: at least 2m 0s · 1 task behind a failure will not run")
    page.page.goto(f"{page.portal.url}/#/runs/t2")
    expect(left).to_have_text("critical path left: not known, slow is past the planned duration")
    assert page.console == []


def test_a_failed_refresh_keeps_the_workers_and_says_they_are_old(page: Page, jobs_runs_served: Portal) -> None:
    project = jobs_runs_served.project
    write_tasks(project)
    log_run(project, "w1", plan_of(project).fingerprint, two_workers("shed-1", "shed-2"), start=START)
    page.sign_in("#/runs/w1")
    path = page.page.locator("[data-test=critical-path]")
    expect(path).to_contain_text("◆ Critical path")
    page.page.route("**/api/panels/runs/**", lambda r: r.fulfill(status=503, json={"error": "source down"}))
    page.page.click("[data-test=refresh]")
    expect(page.page.locator("[data-test=behind]")).to_contain_text("may be out of date")
    expect(page.page.locator("[data-lane]")).to_have_count(2)
    expect(path).to_contain_text("◆ Critical path")


def test_a_task_with_no_end_in_an_ended_run_is_an_outline_and_leaves_the_idle_time_open(
    page: Page, jobs_runs_served: Portal
) -> None:
    steps = [began(0, "a", "shed-1"), (90, RUN_FINISHED, {"state": "abandoned"})]
    log_run(jobs_runs_served.project, "w4", "", steps, start=START + timedelta(hours=1))
    page.sign_in("#/runs/w4")
    card = page.page.locator("[data-test=timeline-card]")
    expect(card.locator("[data-lane-task=a]")).to_have_class(re.compile("fill-outline"))
    expect(card.locator("[data-test=timeline-legend]")).to_have_text("no end in the log; drawn to the end of the run")
    expect(card.locator("[data-test=idle]")).to_have_text("not known")


def test_a_task_started_again_by_its_worker_and_one_with_an_unreadable_time_say_so(
    page: Page, jobs_runs_served: Portal
) -> None:
    project = jobs_runs_served.project
    steps = [
        began(0, "b", "shed-1"), ended(10, "b", 10.0), began(20, "a", "shed-1"), began(320, "a", "shed-1"),
        ended(350, "a", 30.0), (350, RUN_FINISHED, {"state": "succeeded"}),
    ]  # fmt: skip
    log_run(project, "w5", "", steps, start=START + timedelta(hours=1))
    page.sign_in("#/runs/w5")
    card = page.page.locator("[data-test=timeline-card]")
    expect(card.locator("[data-test=timeline-legend]")).to_contain_text(
        "started again by the same worker; when the first attempt stopped is not recorded"
    )
    expect(card.locator("[data-lane-task=a]").first).to_have_class(re.compile("fill-outline"))
    expect(card.locator("[data-test=idle]")).to_have_text("at least 10s")
    page.shot("runs-workers-again")
    log = project / ".bricksmith" / "runlog" / "events.jsonl"
    text = log.read_text(encoding="utf-8")
    log.write_text(
        text.replace((START + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:10.000+00:00"), "half past"), "utf-8"
    )
    page.page.click("[data-test=refresh]")
    expect(card.locator("[data-test=untimed]")).to_have_text(
        "1 task has a time in the log that cannot be read, so not every task is whole on a lane."
    )
    expect(card.locator("[data-test=unplaced]")).to_have_count(0)
    assert page.console == []


def test_a_run_whose_times_cannot_be_read_does_not_say_that_no_worker_is_named(
    page: Page, jobs_runs_served: Portal
) -> None:
    log_run(jobs_runs_served.project, "w8", "", [began(5, "a", "shed-1")], start=START + timedelta(hours=1))
    log = jobs_runs_served.project / ".bricksmith" / "runlog" / "events.jsonl"
    at = (START + timedelta(hours=1, seconds=5)).isoformat(timespec="milliseconds")
    log.write_text(log.read_text(encoding="utf-8").replace(at, "half past"), encoding="utf-8")
    page.sign_in("#/runs/w8")
    expect(page.page.locator("[data-test=no-lanes]")).to_have_text(
        "The log names a worker and no time that can be read for its tasks, so there is no view by worker."
    )


def refresh_periodically(page: Page) -> None:
    """Make the shell's periodic refresh run now, as its timer does, and wait for the run it reads."""
    with page.page.expect_response(re.compile(r"/api/panels/runs/run(\?|$)")):
        page.page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")


def plan_reads(page: Page) -> list[str]:
    """Return the list that collects each plan read the page asks for from now on."""
    asked: list[str] = []
    page.page.on("request", lambda r: asked.append(r.url) if "/panels/runs/plan" in r.url else None)
    return asked


def test_a_new_latest_run_waits_for_a_person_to_look_for_its_plan(page: Page, jobs_runs_served: Portal) -> None:
    project = jobs_runs_served.project
    write_tasks(project)
    asked = plan_reads(page)
    page.sign_in("#/runs")
    path = page.page.locator("[data-test=critical-path]")
    expect(path).to_contain_text("no plan of this project has this run's fingerprint")
    assert len(asked) == 1  # a person opened the screen
    log_run(project, "g1", plan_of(project).fingerprint, FULL, start=START + timedelta(hours=1))
    refresh_periodically(page)
    expect(page.page.locator("[data-test=run-id]")).to_have_text("g1")
    expect(path).to_have_text(
        "Critical path and planned starts not known: the periodic refresh does not look for the plan of a run."
    )
    page.shot("runs-plan-not-looked-for")
    refresh_periodically(page)
    assert len(asked) == 1
    page.page.click("[data-test=look-again]")
    expect(path).to_have_text(f"◆ Critical path: {SOAK} → {WEIGH}")
    expect(page.page.locator("[data-test=look-again]")).to_have_count(0)
    assert len(asked) == 2
    log_run(project, "g2", plan_of(project).fingerprint, FULL, start=START + timedelta(hours=2))
    refresh_periodically(page)
    expect(page.page.locator("[data-test=run-id]")).to_have_text("g2")
    expect(path).to_have_text(f"◆ Critical path: {SOAK} → {WEIGH}")  # the same plan, found before
    assert len(asked) == 2
    assert page.console == []


def test_a_plan_read_that_failed_is_not_tried_again_by_the_periodic_refresh(
    page: Page, jobs_runs_served: Portal
) -> None:
    project = jobs_runs_served.project
    write_tasks(project)
    log_run(project, "g1", plan_of(project).fingerprint, FULL, start=START)
    page.page.route("**/api/panels/runs/plan*", lambda r: r.fulfill(status=503, json={"error": "source down"}))
    asked = plan_reads(page)
    page.sign_in("#/runs/g1")
    path = page.page.locator("[data-test=critical-path]")
    expect(path).to_contain_text("the local plan could not be read (source down)")
    page.page.unroute("**/api/panels/runs/plan*")
    for _ in range(2):
        refresh_periodically(page)
    expect(path).to_contain_text("the local plan could not be read (source down)")
    assert len(asked) == 1
    page.page.click("[data-test=look-again]")
    expect(path).to_have_text(f"◆ Critical path: {SOAK} → {WEIGH}")


def test_a_press_whose_run_read_fails_leaves_no_lookup_to_the_periodic_refresh(
    page: Page, jobs_runs_served: Portal
) -> None:
    project = jobs_runs_served.project
    file = write_tasks(project)
    log_run(project, "g1", plan_of(project).fingerprint, FULL, start=START)
    file.write_text(TASKS.replace('ctx.read("sprout")', 'ctx.read("weigh")'), encoding="utf-8")
    page.sign_in("#/runs/g1")
    path = page.page.locator("[data-test=critical-path]")
    expect(path).to_contain_text("no plan of this project has this run's fingerprint")
    file.write_text(TASKS, encoding="utf-8")

    def lost(route: Any) -> None:  # noqa: ANN401 - Playwright's route: the server answers and the answer is lost
        route.fetch()
        route.fulfill(status=503, json={"error": "source down"})

    asked = plan_reads(page)
    page.page.route("**/api/panels/runs/run?*", lost)
    page.page.click("[data-test=refresh]")
    behind = page.page.locator("[data-test=behind]")
    expect(behind).to_be_visible()
    page.page.unroute("**/api/panels/runs/run?*")
    refresh_periodically(page)
    expect(behind).to_have_count(0)
    expect(path).to_contain_text("the periodic refresh does not look for the plan of a run")
    assert asked == []
    page.page.route("**/api/panels/runs/run?*", lost)
    page.page.click("[data-test=refresh]")
    expect(behind).to_be_visible()
    page.page.unroute("**/api/panels/runs/run?*")
    behind.locator("button").click()  # the notice's own button is a person asking too
    expect(path).to_have_text(f"◆ Critical path: {SOAK} → {WEIGH}")


def test_a_plan_found_after_another_run_was_opened_leaves_that_run_on_screen(
    page: Page, jobs_runs_served: Portal
) -> None:
    write_tasks(jobs_runs_served.project)
    held: list[Any] = []
    page.page.route("**/api/panels/runs/plan*", held.append)
    page.sign_in("#/runs/r2")
    expect(page.page.locator("[data-test=critical-path]")).to_have_text("Critical path: reading the local plan…")
    page.page.goto(f"{page.portal.url}/#/runs/q7")
    shown = page.page.locator("[data-test=run-id]")
    expect(shown).to_have_text("q7")
    with page.page.expect_response(re.compile(r"/api/panels/runs/run\?")) as reread:
        held[0].continue_()
    assert reread.value.url.endswith("run_id=q7")
    expect(page.page.locator("[data-test=critical-path]")).to_have_text("◆ Critical path: a → b")
    expect(shown).to_have_text("q7")
    assert page.console == []


def _describe(fake: FakeJobs) -> None:
    """Give the first job what a job is made of, and the second more tasks than the list carries."""
    notebook = SimpleNamespace(job_cluster_key="small", notebook_task=SimpleNamespace(warehouse_id=None))
    daily = fake.jobs[0]
    daily.creator_user_name = "grower@example.com"
    daily.settings.job_clusters = [SimpleNamespace(job_cluster_key="small", new_cluster=SimpleNamespace())]
    daily.settings.tasks = [notebook, notebook, SimpleNamespace(sql_task=SimpleNamespace())]
    daily.settings.parameters = [
        SimpleNamespace(name="region", default="north"), SimpleNamespace(name="api_token", default="frost-1234"),
        SimpleNamespace(name="note", default=""),
    ]  # fmt: skip
    hourly = fake.jobs[1]
    hourly.settings.tasks = [SimpleNamespace(python_wheel_task=SimpleNamespace())] * 100
    hourly.has_more = True


def test_the_job_says_who_runs_it_and_what_it_is_made_of(page: Page, jobs_runs_served: Portal) -> None:
    _describe(jobs_runs_served.fake)
    page.sign_in("#/jobs")
    daily = page.page.locator("[data-job='1']")
    expect(daily.locator("td").first).to_contain_text("job 1 · 3 tasks", use_inner_text=True)
    expect(daily.locator("td").last).to_have_text("job cluster + other")
    expect(page.page.locator("[data-job='2'] td").first).to_contain_text("at least 100 tasks", use_inner_text=True)
    expect(page.page.locator("[data-job='2'] td").last).to_have_text("serverless (first 100)")
    detail = page.page.locator("[data-test=detail]")
    expect(detail.locator("[data-test=run-as]")).to_have_text("loader@example.com")
    expect(detail.locator("[data-test=creator]")).to_have_text("grower@example.com")
    expect(detail.locator("[data-test=job-tasks]")).to_have_text("3 tasks")
    expect(detail.locator("[data-test=compute]")).to_have_text("job cluster, and 1 task naming none")
    expect(detail.locator("[data-parameter=region] dd")).to_have_text("north")
    expect(detail.locator("[data-parameter=api_token] dd")).to_have_text("hidden: the name looks like a secret")
    expect(detail.locator("[data-parameter=note] dd")).to_have_text("empty by default")
    expect(page.page.locator("body")).not_to_contain_text("frost-1234")
    expect(detail.locator("[data-test=dbu]")).to_have_text("no Costs panel in this portal")
    page.shot("jobs-what-a-job-is")


def test_a_job_the_list_cut_at_100_tasks_is_a_floor(page: Page, jobs_runs_served: Portal) -> None:
    daily = jobs_runs_served.fake.jobs[0]  # as the base list answers: the first 100 tasks and ``has_more``
    daily.settings.tasks = [SimpleNamespace(python_wheel_task=SimpleNamespace())] * 100
    daily.has_more = True
    page.sign_in("#/jobs")
    expect(page.page.locator("[data-job='1'] td").first).to_contain_text("at least 100 tasks", use_inner_text=True)
    expect(page.page.locator("[data-job='1'] td").last).to_have_text("serverless (first 100)")
    expect(page.page.locator("[data-test=detail] [data-test=run-as]")).to_have_text("loader@example.com")


def test_a_job_the_answer_says_nothing_of_says_so(page: Page) -> None:
    page.sign_in("#/jobs")
    detail = page.page.locator("[data-test=detail]")
    expect(detail.locator("[data-test=creator]")).to_have_text("not in the answer")
    expect(detail.locator("[data-test=job-tasks]")).to_have_text("none declared")
    expect(detail.locator("[data-test=compute]")).to_have_text("no task declared")
    expect(detail.locator("[data-test=parameters]")).to_contain_text("No job parameter declared.")


def test_a_run_as_that_is_refused_says_why_and_a_person_reads_it_again(
    page: Page, jobs_runs_served: Portal, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = jobs_runs_served.fake
    real = fake.get

    def refuse(**_kwargs: Any) -> None:  # noqa: ANN401
        msg = "PERMISSION_DENIED: no view permission"
        raise RuntimeError(msg)

    monkeypatch.setattr(fake, "get", refuse)
    page.sign_in("#/jobs")
    said = page.page.locator("[data-test=detail] [data-test=run-as]")
    expect(said).to_contain_text("not read: permission denied")
    expect(page.page.locator("[data-test=jobs-table]")).to_be_visible()
    monkeypatch.setattr(fake, "get", real)
    said.locator("[data-test=run-as-again]").click()
    expect(said).to_have_text("loader@example.com")


def test_run_as_is_asked_when_a_job_is_opened_and_a_failed_read_again_keeps_it(
    page: Page, jobs_runs_served: Portal
) -> None:
    page.sign_in("#/jobs")
    said = page.page.locator("[data-test=detail] [data-test=run-as]")
    expect(said).to_have_text("loader@example.com")
    assert jobs_runs_served.fake.calls.count("get") == 1
    page.page.route("**/api/panels/jobs/job?*", lambda r: r.fulfill(status=503, json={"error": "source down"}))
    page.page.click("[data-test=refresh]")
    expect(page.page.locator("[data-test=behind]")).to_contain_text("source down")
    expect(said).to_have_text("loader@example.com")


class _Billing(FakeSql):
    """The billing tables with the usage of the daily load only; ``broken`` refuses every statement."""

    broken = False

    def run(self, statement: str, params: dict[str, object] | None = None) -> list[dict[str, Any]]:
        """Answer as the fake does, unless broken."""
        if self.broken:
            msg = "PERMISSION_DENIED"
            raise RuntimeError(msg)
        return super().run(statement, params)


@pytest.fixture
def jobs_spend_billing() -> _Billing:
    return _Billing([{**DAILY[0], "job_id": "1", "day": "2026-03-03", "dbus": "12.34"}], [])


@pytest.fixture
def jobs_spend_served(tmp_path: Path, jobs_spend_billing: _Billing) -> Iterator[Portal]:
    """The portal with a Costs panel over the fake billing tables."""
    listed = SimpleNamespace(list=lambda **_k: [job(1, "Daily load", "demo"), job(2, "Hourly refresh", "demo")])
    costs = Costs(
        lambda _profile: SimpleNamespace(jobs=listed), sdk=True, now=lambda: NOW,
        runner=lambda _client, _warehouse: jobs_spend_billing,
    )  # fmt: skip
    started = Portal(tmp_path, costs=costs).start()
    yield started
    started.stop()


@pytest.mark.parametrize("broken", [False, True])
def test_dbu_comes_from_the_answer_costs_keeps(
    browser: Any,  # noqa: ANN401 - Playwright's browser
    jobs_spend_served: Portal,
    jobs_spend_billing: _Billing,
    tmp_path: Path,
    *,
    broken: bool,
) -> None:
    jobs_spend_billing.broken = broken
    context = new_context(browser)
    page = Page(context, cast("Any", jobs_spend_served), tmp_path)
    page.sign_in("#/costs")  # Costs is where the billing statements start
    page.page.wait_for_selector("[data-test=refresh]")
    state = page.page.locator("[data-panel=costs] .sr-only[data-state]")
    expect(state).to_have_text("unknown" if broken else "ok")
    asked: list[str] = []
    page.page.on("request", lambda r: asked.append(r.url))
    page.page.evaluate("location.hash = '#/jobs'")
    said = page.page.locator("[data-test=detail] [data-test=dbu]")
    if broken:
        expect(said).to_have_text("no billing answer kept: open Costs")
    else:
        expect(said).to_contain_text("12.3 DBU")
        page.page.locator("[data-job='2'] .row-pick").click()
        expect(said).to_contain_text("none billed")
    assert any("/api/panels/costs/stored" in url for url in asked)
    assert not any("/api/panels/costs/overview" in url for url in asked)
    context.close()


def test_a_job_the_costs_answer_did_not_read_says_so_not_zero(
    browser: Any,  # noqa: ANN401 - Playwright's browser
    jobs_spend_served: Portal,
    tmp_path: Path,
) -> None:
    context = new_context(browser)
    page = Page(context, cast("Any", jobs_spend_served), tmp_path)
    kept = {
        "stored": True, "days": 30, "generated": "2026-03-04T09:00:00+00:00", "job_ids": ["1"],
        "usage": {},
    }  # fmt: skip
    page.page.route("**/api/panels/costs/stored", lambda r: r.fulfill(json=kept))
    page.sign_in("#/jobs")
    said = page.page.locator("[data-test=detail] [data-test=dbu]")
    expect(said).to_contain_text("none billed")
    page.page.locator("[data-job='2'] .row-pick").click()
    expect(said).to_contain_text("this job was not in the Costs read")
    page.page.route("**/api/panels/costs/stored", lambda r: r.fulfill(status=503, json={"error": "source down"}))
    page.page.click("[data-test=refresh]")
    expect(page.page.locator("[data-test=behind]")).to_contain_text("source down")
    expect(said).to_contain_text("this job was not in the Costs read")
    context.close()
