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
from bricksmith.portal import jobsource
from bricksmith.portal.config import PortalConfig
from bricksmith.portal.panels.costs import Costs
from bricksmith.portal.panels.home import PANEL as HOME
from bricksmith.portal.panels.jobs import Jobs
from bricksmith.portal.panels.runs import TRACES, Runs
from bricksmith.portal.registry import Registry
from bricksmith.portal.server import create_portal
from bricksmith.portal.session import Session, link
from tests.fixtures.jobs_api import JobsApi
from tests.fixtures.portal_browser import Page, new_context
from tests.unit.portal.browser.harness import serve
from tests.unit.portal.test_portal_costs import DAILY, FakeSql
from tests.unit.portal.test_portal_jobsource import NOW, job, run
from tests.unit.portal.test_portal_jobsource import Jobs as FakeJobs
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
    page.expect_nav_states({"home": "ok", "jobs": "attention", "runs": "attention"})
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
    assert "critical path clean." in str(page.page.locator("[data-test=timeline]").get_attribute("aria-label"))
    expect(page.page.locator("[data-test=critical-path]")).to_have_text("◆ Critical path: clean", use_inner_text=True)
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
    expect(page.page.locator("[data-test=critical-path]")).to_have_text(
        "◆ Critical path: clean → report", use_inner_text=True
    )
    tasks = page.page.locator("[data-test=tasks] tbody tr")
    expect(tasks).to_have_count(3)
    expect(page.page.locator("[data-task=clean]")).to_contain_text("◆", use_inner_text=True)
    detail = page.page.locator("[data-test=task-detail]")  # the failed task is chosen first
    expect(detail.locator("h2")).to_have_text("clean")
    expect(detail.locator("[data-test=task-error]")).to_contain_text("bad rows", use_inner_text=True)
    expect(detail.locator("[data-test=blocks]")).to_have_text("report", use_inner_text=True)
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


def test_the_sdk_client_shows_a_job_over_100_tasks_as_a_floor(
    page: Page, jobs_runs_served: Portal, monkeypatch: pytest.MonkeyPatch
) -> None:
    api = JobsApi({1: ("Big planting", "demo", 130)})
    client: Any = api.client(monkeypatch)
    jobs_runs_served.fake = client.jobs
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


def test_a_job_the_costs_answer_left_out_says_so_not_zero(
    browser: Any,  # noqa: ANN401 - Playwright's browser
    jobs_spend_served: Portal,
    tmp_path: Path,
) -> None:
    context = new_context(browser)
    page = Page(context, cast("Any", jobs_spend_served), tmp_path)
    kept = {
        "stored": True, "days": 30, "generated": "2026-03-04T09:00:00+00:00", "job_ids": ["1"],
        "jobs_with_usage": 25, "by_job": [{"job_id": str(n), "dbus": 9.0} for n in range(100, 120)],
    }  # fmt: skip
    page.page.route("**/api/panels/costs/stored", lambda r: r.fulfill(json=kept))
    page.sign_in("#/jobs")
    said = page.page.locator("[data-test=detail] [data-test=dbu]")
    expect(said).to_contain_text("not among the 20 costliest")
    page.page.locator("[data-job='2'] .row-pick").click()
    expect(said).to_contain_text("this job was not in the Costs read")
    page.page.route("**/api/panels/costs/stored", lambda r: r.fulfill(status=503, json={"error": "source down"}))
    page.page.click("[data-test=refresh]")
    expect(page.page.locator("[data-test=behind]")).to_contain_text("source down")
    expect(said).to_contain_text("this job was not in the Costs read")
    context.close()
