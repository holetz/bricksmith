"""The ``now`` read of Home: the next runs, the day and the domains from kept answers, with no read of any source."""

# ruff: noqa: ARG002 - the fakes keep the signatures they stand for

from __future__ import annotations

import threading
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, NoReturn

import pytest
from starlette.testclient import TestClient

from bricksmith.app.cache import ReadCache
from bricksmith.monitor.stability.ops import Operations
from bricksmith.ops.runlog import DEFAULT_PATH, RunLogSink
from bricksmith.portal import monitoring
from bricksmith.portal.config import PortalConfig
from bricksmith.portal.panel import PortalContext
from bricksmith.portal.panels import runs as runs_panel
from bricksmith.portal.panels.home import EVENTS, Home
from bricksmith.portal.panels.jobs import Jobs
from bricksmith.portal.panels.runs import Runs
from bricksmith.portal.panels.stability import Stability
from bricksmith.portal.registry import Registry
from bricksmith.portal.server import create_portal
from bricksmith.portal.session import Session
from tests.unit.portal.test_portal_jobsource import NOW, job, run
from tests.unit.portal.test_portal_jobsource import Jobs as FakeJobs
from tests.unit.portal.test_portal_runs import _short

if TYPE_CHECKING:
    from pathlib import Path

HOST = "127.0.0.1:9000"
TOKEN = "h" * 40
BEARER = {"authorization": f"Bearer {TOKEN}"}
CONFIG = PortalConfig(profile="free", warehouse="wh1", tables={"monitoring": {"scope": "main.mon"}})
UNREAD = {"read": "no"}


def cron(expression: str, timezone: str = "UTC", *, paused: bool = False) -> SimpleNamespace:
    status = "PAUSED" if paused else "UNPAUSED"
    return SimpleNamespace(quartz_cron_expression=expression, timezone_id=timezone, pause_status=status)


class Sources:
    """The three sources behind the panels: a Jobs API, a warehouse and a project folder, each counting its reads."""

    def __init__(self, project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.project, self.api = project, FakeJobs()
        self.statements: list[str] = []
        self.logs = 0
        self.datasets: list[dict[str, Any]] = [
            {"dataset": "beds", "status": "green", "open_alerts": 0, "domain": "Soil"}
        ]
        self.failing = False
        monkeypatch.setattr(monitoring, "build_ops", lambda *_a: {"stability": Operations(self, "main.mon")})
        read = runs_panel.read_runs

        def counted(path: Path) -> Any:  # noqa: ANN401 - the run log
            self.logs += 1
            return read(path)

        monkeypatch.setattr(runs_panel, "read_runs", counted)
        self.home = Home(now=lambda: NOW)
        jobs = Jobs(self._workspace, sdk=True)
        real = jobs.jobs_source

        def pinned(ctx: PortalContext) -> Any:  # noqa: ANN401 - the jobs source
            found = real(ctx)
            found._now = lambda: NOW  # noqa: SLF001 - the panel gives its source no clock
            return found

        monkeypatch.setattr(jobs, "jobs_source", pinned)
        self.panels = [self.home, jobs, Runs(now=lambda: NOW), Stability()]
        self.registry = Registry(self.panels)
        self.ctx = PortalContext(project, CONFIG, identity="ana@example.com")

    def _workspace(self, _profile: str) -> SimpleNamespace:
        return SimpleNamespace(jobs=self.api)

    def run(self, statement: str, params: Any = None) -> list[dict[str, Any]]:  # noqa: ANN401 - the SQL runner
        self.statements.append(statement)
        if self.failing:
            self.fail()
        return self.datasets if "stability_datasets" in statement else []

    def fail(self, **_: object) -> NoReturn:
        msg = "https://ana:watering-can@seeds.invalid/api refused"
        raise RuntimeError(msg)

    @property
    def reads(self) -> tuple[int, int, int]:
        """How many calls each source got."""
        return len(self.api.calls), len(self.statements), self.logs

    def refresh(self) -> None:
        """Compute every summary, as Home's own figures do."""
        for panel in self.panels:
            self.registry.summary(panel, self.ctx)

    def now(self) -> dict[str, Any]:
        """Return the read, and prove that no source was asked."""
        before = self.reads
        found = self.home.read_now(self.ctx, {})
        assert self.reads == before
        return found


@pytest.fixture
def sources(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Sources:
    return Sources(tmp_path, monkeypatch)


def test_before_any_read_each_part_says_so_and_asks_nothing(sources: Sources) -> None:
    assert sources.now() == {"jobs": UNREAD, "runs": UNREAD, "stability": UNREAD}
    assert sources.reads == (0, 0, 0)


def test_the_next_runs_come_from_the_schedules_that_are_on(sources: Sources) -> None:
    sources.api.jobs = [
        job(1, "Water the beds", None, cron("0 30 6 * * ?", "America/Sao_Paulo")),
        job(2, "Turn the compost", None, cron("0 0 * * * ?")),
        job(3, "Count the seeds", None, cron("0 0 9 * * ?", paused=True)),
        job(4, "Air the shed", None),
        job(5, "Prune", None, cron("0 0 9 L * ?")),  # the evaluator does not read "the last day"
    ]
    sources.api.runs = {n: [] for n in range(1, 6)}
    sources.refresh()
    found = sources.now()["jobs"]["next"]
    assert [(r["job"], r["at"], r["timezone"]) for r in found["runs"]] == [
        ("Turn the compost", "2026-03-04T11:00:00+00:00", "UTC"),
        ("Water the beds", "2026-03-05T09:30:00+00:00", "America/Sao_Paulo"),
    ]
    assert {k: v for k, v in found.items() if k != "runs"} == {
        "count": 2, "paused": 1, "unknown": 1, "jobs": 5, "unscheduled": 1,
    }  # fmt: skip


def test_the_next_run_is_never_one_that_passed_since_the_jobs_were_read(sources: Sources) -> None:
    sources.api.jobs = [job(1, "Water the beds", None, cron("0 0/5 * * * ?"))]
    sources.refresh()
    sources.home._now = lambda: NOW + timedelta(minutes=17)  # noqa: SLF001 - time goes by, the answer does not
    assert sources.now()["jobs"]["next"]["runs"][0]["at"] == "2026-03-04T10:20:00+00:00"


def test_at_most_five_next_runs_are_sent_and_all_are_counted(sources: Sources) -> None:
    sources.api.jobs = [job(n, f"Bed {n}", None, cron(f"0 {n} * * * ?")) for n in range(1, 8)]
    sources.api.runs = {n: [] for n in range(1, 8)}
    sources.refresh()
    found = sources.now()["jobs"]["next"]
    assert [r["job"] for r in found["runs"]] == [f"Bed {n}" for n in range(1, 6)]
    assert found["count"] == 7


def test_the_day_has_the_starts_and_the_ends_newest_first(sources: Sources) -> None:
    skipped = run(12, 1, "SKIPPED", None, 1)
    lost = run(13, 1, "INTERNAL_ERROR", None, 0.5)
    lost.end_time = 0
    going = run(14, 1, "RUNNING", None, 0.1)
    going.end_time = 0
    sources.api.jobs = [job(1, "Water the beds", None)]
    sources.api.runs = {1: [going, lost, skipped, run(11, 1, "TERMINATED", "FAILED", 2)]}
    _short(RunLogSink.for_project(sources.project), "spring sowing", NOW - timedelta(hours=1), "succeeded", 120)
    sources.refresh()
    found = sources.now()
    events = [(e["run"], e["what"], e["state"], e["endless"], e["at"][11:16]) for e in found["jobs"]["events"]]
    assert events == [
        ("14", "started", "running", False, "09:54"),
        ("13", "started", "failed", True, "09:30"),
        ("12", "ended", "skipped", False, "09:05"),
        ("11", "ended", "failed", False, "08:05"),
        ("11", "started", "failed", False, "08:00"),
    ]
    assert {(e["title"], e["href"]) for e in found["jobs"]["events"]} == {("Water the beds", "#/jobs/1")}
    assert [(e["what"], e["at"][11:16], e["href"]) for e in found["runs"]["events"]] == [
        ("ended", "09:02", "#/runs/spring%20sowing"), ("started", "09:00", "#/runs/spring%20sowing"),
    ]  # fmt: skip


def test_a_day_the_read_did_not_cover_says_from_when(sources: Sources) -> None:
    sources.api.jobs = [job(1, "Water the beds", None)]
    sources.api.runs = {1: [run(n, 1, "TERMINATED", "SUCCESS", n / 20) for n in range(1, 300)]}
    sources.refresh()
    found = sources.now()["jobs"]
    assert found["since"] == "2026-03-03T10:00:00+00:00"
    assert found["floors"] == [{"job": "Water the beds", "since": "2026-03-04T05:00:00+00:00"}]
    assert found["cut"] == ""


def test_the_events_sent_have_a_bound_and_the_answer_says_where_it_fell(sources: Sources) -> None:
    sink = RunLogSink.for_project(sources.project)
    for n in range(EVENTS):
        _short(sink, f"r{n}", NOW - timedelta(minutes=2 * n + 2), "succeeded")
    sources.refresh()
    found = sources.now()["runs"]
    assert len(found["events"]) == EVENTS
    assert found["cut"] == found["events"][-1]["at"]


def test_the_domains_have_the_worst_state_and_the_counts(sources: Sources) -> None:
    def row(name: str, status: str | None, alerts: object, domain: str | None) -> dict[str, Any]:
        return {"dataset": name, "status": status, "open_alerts": alerts, "domain": domain}

    sources.datasets = [
        row("beds", "green", 0, "Soil"), row("compost", "yellow", 1, "Soil"), row("pots", None, None, "Soil"),
        row("lots", "red", "3", "Seeds"), row("shed", "green", 0, "Tools"), row("misc", "red", 9, None),
        row("bins", None, 0, "Barn"),
    ]  # fmt: skip
    sources.refresh()
    found = sources.now()["stability"]
    assert [(d["domain"], d["state"], d["datasets"], d["open_alerts"], d["uncounted"]) for d in found["domains"]] == [
        ("Seeds", "critical", 1, 3, 0), ("Soil", "attention", 3, 1, 1), ("Barn", "unknown", 1, 0, 0),
        ("Tools", "ok", 1, 0, 0),
    ]  # fmt: skip
    assert (found["undeclared"], found["alerts_unread"]) == (1, False)


def test_with_no_declared_domain_there_is_none_to_show(sources: Sources) -> None:
    sources.datasets = [{"dataset": "beds", "status": "green", "open_alerts": 0, "domain": ""}]
    sources.refresh()
    assert sources.now()["stability"]["domains"] == []


def test_a_first_read_that_fails_is_not_an_empty_day(sources: Sources, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sources.api, "list", sources.fail)
    sources.failing = True
    (sources.project / DEFAULT_PATH).mkdir(parents=True)
    sources.refresh()
    assert sources.now() == {name: {"read": "failed"} for name in ("jobs", "runs", "stability")}


def test_a_refresh_that_fails_after_a_good_one_keeps_the_parts_and_says_so(
    sources: Sources, monkeypatch: pytest.MonkeyPatch
) -> None:
    sources.refresh()
    good = sources.now()
    monkeypatch.setattr(sources.api, "list", sources.fail)
    sources.failing = True
    monkeypatch.setattr(runs_panel, "read_runs", lambda _path: sources.fail())
    sources.refresh()
    later = sources.now()
    for name, part in good.items():
        assert not part["behind"]
        assert later[name] == {**part, "behind": True}
    assert "watering-can" not in str(later)


def test_a_source_that_can_no_longer_be_built_leaves_the_kept_answer_behind(
    sources: Sources, monkeypatch: pytest.MonkeyPatch
) -> None:
    sources.refresh()
    good = sources.now()
    (sources.project / "databricks.yml").write_bytes(b"bundle:\n  name: caf\xe9\n")  # not UTF-8
    monkeypatch.setattr(monitoring, "build_ops", lambda *_a: sources.fail())
    log = sources.project / DEFAULT_PATH
    log.unlink(missing_ok=True)
    log.mkdir(parents=True)
    sources.refresh()
    assert sources.now() == {name: {**part, "behind": True} for name, part in good.items()}


def _client(sources: Sources) -> TestClient:
    app = create_portal(
        sources.registry, project=sources.project, config=CONFIG, allowed_hosts=(HOST,), session=Session(TOKEN),
        cache=ReadCache(),
    )  # fmt: skip
    return TestClient(app, base_url=f"http://{HOST}", headers=BEARER)


def test_the_route_reads_no_source_is_never_cached_and_does_not_wait_for_a_slow_jobs_read(
    sources: Sources, monkeypatch: pytest.MonkeyPatch
) -> None:
    release, listed = threading.Event(), sources.api.list
    monkeypatch.setattr(sources.api, "list", lambda **kw: release.wait(30) and listed(**kw))
    client = _client(sources)
    client.app.state.portal.summaries.panels_wait = 0.05  # type: ignore[attr-defined]
    try:
        assert client.get("/api/panels").status_code == 200  # the summary of Jobs is under way and blocked
        reply = client.get("/api/panels/home/now")
        assert (reply.status_code, reply.json()["jobs"]) == (200, UNREAD)
    finally:
        release.set()
    client.app.state.portal.summaries.panels_wait = 30  # type: ignore[attr-defined]
    client.get("/api/panels")
    before = sources.reads
    reply = client.get("/api/panels/home/now")
    assert reply.headers["x-cache"] == "miss"
    assert reply.json()["jobs"]["read"] == "yes"
    client.get("/api/panels/home/now", headers={"x-read-again": "press-1"})  # not even when a person asks
    assert sources.reads == before


def test_the_answers_of_one_person_are_not_shown_to_another(sources: Sources) -> None:
    sources.refresh()
    other = PortalContext(sources.project, CONFIG, identity="bo@example.com", answers=sources.ctx.answers)
    assert sources.home.read_now(other, {}) == {"jobs": UNREAD, "runs": UNREAD, "stability": UNREAD}


def test_the_clock_of_the_panel_is_the_real_one_by_default() -> None:
    assert abs(Home()._now() - datetime.now(UTC)) < timedelta(minutes=1)  # noqa: SLF001 - what a user gets
