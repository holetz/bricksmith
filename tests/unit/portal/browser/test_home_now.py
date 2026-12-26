"""Home's next runs, today, the health of each domain and the greeting in Chromium, over the real panels' kept answers.

The browser's clock is fixed at the time the fake sources answer, in a time zone that is not the server's.
"""

from __future__ import annotations

import os
import socket
import threading
from datetime import timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
import uvicorn
from playwright.sync_api import expect

from bricksmith.app.access import Identity
from bricksmith.ops.runlog import DEFAULT_PATH, RunLogSink
from bricksmith.portal.answers import Answers
from bricksmith.portal.config import PortalConfig
from bricksmith.portal.panels import runs as runs_panel
from bricksmith.portal.server import create_portal
from bricksmith.portal.session import Session
from tests.fixtures.portal_browser import Page, new_context
from tests.unit.portal.browser.harness import TOKEN, Harness
from tests.unit.portal.test_portal_home_now import CONFIG, Sources, cron
from tests.unit.portal.test_portal_jobsource import NOW, job, run
from tests.unit.portal.test_portal_runs import _short

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

ZONE = "America/Sao_Paulo"  # 07:00 there when the sources answer, at 10:00 UTC
SOIL = {"dataset": "beds", "status": "green", "open_alerts": 0, "domain": "Soil"}


class NowHarness(Harness):
    """The portal with Home, Jobs, Runs and Stability over the counted sources."""

    def __init__(self, root: Path, monkeypatch: pytest.MonkeyPatch, config: PortalConfig = CONFIG) -> None:
        """Build the app over ``root``; the answers are kept as read when the sources answer."""
        project = root / "seed-bank"
        project.mkdir()
        self.sources = Sources(project, monkeypatch)
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self.port = probe.getsockname()[1]
        self.url = f"http://127.0.0.1:{self.port}"
        self.session = Session(TOKEN)
        self.app = create_portal(
            self.sources.registry, project=project, config=config, allowed_hosts=(f"127.0.0.1:{self.port}",),
            session=self.session,
        )  # fmt: skip
        self.front = self.app.state.portal
        self.front.local = Identity("ana@example.com", name="Ana Moss")
        self.front.answers = Answers(clock=lambda: NOW)
        self.server = uvicorn.Server(uvicorn.Config(self.app, host="127.0.0.1", port=self.port, log_level="error"))
        self._thread = threading.Thread(target=self.server.run, daemon=True)


type HomeOpened = Callable[..., tuple[Page, NowHarness]]


@pytest.fixture
def home_opened(browser: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[HomeOpened]:  # noqa: ANN401
    """Serve the portal after ``arrange`` set its sources, and open Home at ``NOW`` in the browser's zone."""
    ends: list[Callable[[], None]] = []

    def go(
        arrange: Callable[[Sources], object] = lambda _s: None,
        *,
        zone: str = ZONE,
        config: PortalConfig = CONFIG,
        before: Callable[[NowHarness], object] = lambda _h: None,
        at: timedelta = timedelta(),
    ) -> tuple[Page, NowHarness]:
        harness = NowHarness(tmp_path, monkeypatch, config)
        arrange(harness.sources)
        before(harness)
        harness.start()
        ends.append(harness.stop)
        context = new_context(browser, timezone_id=zone, viewport={"width": 1440, "height": 900})
        ends.append(context.close)
        page = Page(context, harness, Path(os.environ.get("BRICKSMITH_SHOTS") or tmp_path))
        page.page.clock.set_fixed_time(NOW + at)
        page.sign_in()
        return page, harness

    yield go
    for end in reversed(ends):
        end()


def _card(page: Page, name: str) -> Any:  # noqa: ANN401 - a Playwright locator
    return page.page.locator(f"[data-test={name}]")


def _busy(sources: Sources) -> None:
    sources.api.jobs = [
        job(1, "Water the beds", None, cron("0 30 6 * * ?", ZONE)),
        job(2, "Turn the compost", None, cron("0 0 21 * * ?", "Asia/Tokyo")),
        job(3, "Count the seeds", None, cron("0 0 9 * * ?", paused=True)),
    ]
    late = run(9, 1, "TERMINATED", "SUCCESS", 7.5)  # 02:30 UTC: yesterday 23:30 for the person
    sources.api.runs = {1: [run(11, 1, "TERMINATED", "FAILED", 2), late], 2: [], 3: []}
    _short(RunLogSink.for_project(sources.project), "spring", NOW - timedelta(hours=1), "succeeded", 120)
    sources.datasets = [SOIL, {**SOIL, "dataset": "lots", "status": "red", "domain": "Seeds", "open_alerts": 2}]


def test_the_blocks_show_the_persons_day_the_next_runs_the_domains_and_the_name(home_opened: HomeOpened) -> None:
    page, _ = home_opened(_busy)
    expect(_card(page, "greeting")).to_have_text("Good morning, Ana Moss")
    runs = _card(page, "next").locator("li")
    expect(runs).to_have_count(2)
    expect(runs.nth(0)).to_contain_text("Turn the compost")
    expect(runs.nth(0)).to_contain_text("21:00 in Asia/Tokyo")
    expect(runs.nth(0).locator("time")).to_have_text("today 09:00")
    expect(runs.nth(1).locator("time")).to_have_text("tomorrow 06:30")
    expect(runs.nth(1)).not_to_contain_text(ZONE)  # the job's zone is the person's own
    expect(_card(page, "next-notes")).to_have_text("1 paused schedule not listed.")
    events = _card(page, "events").locator("li")
    assert [e.inner_text().split("\n")[:2] for e in events.all()] == [
        ["06:02", "Run spring succeeded"], ["06:00", "Run spring started"],
        ["05:05", "Water the beds failed"], ["05:00", "Water the beds started"],
    ]  # fmt: skip
    expect(events.nth(0).locator("a")).to_have_attribute("href", "#/runs/spring")
    expect(events.nth(2).locator("a")).to_have_attribute("href", "#/jobs/1")
    expect(runs.nth(0).locator("a")).to_have_attribute("href", "#/jobs/2")
    expect(runs.nth(1).locator("a")).to_have_attribute("href", "#/jobs/1")
    expect(_card(page, "today-notes")).to_have_count(0)
    rows = _card(page, "health").locator("tbody tr")
    assert [r.get_attribute("data-domain") for r in rows.all()] == ["Seeds", "Soil"]
    expect(rows.nth(0)).to_contain_text("critical")
    page.shot("home-now")
    rows.nth(0).locator("a").click()
    expect(page.page.locator("[data-test=overview-domain]")).to_have_value("Seeds")
    expect(page.page.locator("[data-test=status-card]")).to_have_count(1)
    assert page.console == []


def test_another_zone_has_another_day(home_opened: HomeOpened) -> None:
    page, _ = home_opened(_busy, zone="Asia/Tokyo")  # 19:00 there; the day began at 15:00 UTC the day before
    expect(_card(page, "greeting")).to_have_text("Good evening, Ana Moss")
    events = _card(page, "events").locator("li")
    expect(events).to_have_count(6)  # the run of 02:30 UTC is of this day too
    expect(events.last).to_contain_text("11:30")
    expect(_card(page, "next").locator("li").nth(0).locator("time")).to_have_text("today 21:00")
    expect(_card(page, "next").locator("li").nth(1)).to_contain_text("06:30 in America/Sao_Paulo")


def _nothing(sources: Sources) -> None:
    sources.api.jobs, sources.api.runs, sources.datasets = [], {}, []


@pytest.mark.parametrize(
    ("zone", "today"),
    [(ZONE, ["afternoon", "forenoon", "morning"]), ("Asia/Tokyo", ["forenoon", "morning", "night"])],
)
def test_a_run_of_another_day_is_not_of_today(home_opened: HomeOpened, zone: str, today: list[str]) -> None:
    def arrange(sources: Sources) -> None:
        _nothing(sources)
        sink = RunLogSink.for_project(sources.project)
        # the day is 03:00 to 03:00 UTC in Sao Paulo and 15:00 to 15:00 UTC in Tokyo; it is 10:00 UTC
        hours = {"yesterday": -20, "night": -8, "morning": -1, "forenoon": 4, "afternoon": 5, "tomorrow": 17}
        for name, away in {**hours, "after": 41, "week": 24 * 7, "month": 24 * 30}.items():
            _short(sink, name, NOW + timedelta(hours=away), "succeeded")
        _short(sink, "far", NOW.replace(year=9999), "succeeded")

    page, _ = home_opened(arrange, zone=zone)
    events = _card(page, "events").locator("li")
    expect(events.first).to_be_visible()
    seen = [(e.get_attribute("data-run"), e.get_attribute("data-event")) for e in events.all()]
    assert seen == [(name, what) for name in today for what in ("ended", "started")]
    expect(_card(page, "today-notes")).to_have_count(0)


def test_sources_that_hold_nothing_say_none_and_no_domain_has_no_card(home_opened: HomeOpened) -> None:
    page, _ = home_opened(_nothing)
    expect(_card(page, "next-runs")).to_contain_text("This project has no job.")
    expect(_card(page, "today")).to_contain_text("Nothing started or ended today in Jobs and Runs.")
    expect(_card(page, "health")).to_have_count(0)


@pytest.mark.parametrize(
    ("schedules", "said"),
    [
        ([cron("0 0 9 * * ?", paused=True)], "The only schedule is paused."),
        ([cron("0 0 9 * * ?", paused=True)] * 2, "All 2 schedules are paused."),
        ([None], "No job has a cron schedule."),
        ([cron("0 0 9 * * ?", paused=True), None], "No next run: 1 schedule paused, 1 job with no cron schedule."),
        ([cron("0 0 9 L * ?")], "No next run is known."),
    ],
)
def test_why_no_run_is_next(home_opened: HomeOpened, schedules: list[Any], said: str) -> None:
    def arrange(sources: Sources) -> None:
        sources.api.jobs = [job(n, f"Bed {n}", None, cron) for n, cron in enumerate(schedules)]
        sources.api.runs = {n: [] for n in range(len(schedules))}

    page, _ = home_opened(arrange)
    expect(_card(page, "next-runs")).to_contain_text(said)


def test_a_day_that_was_not_read_whole_says_from_when_and_never_none(home_opened: HomeOpened) -> None:
    def arrange(sources: Sources) -> None:
        sources.api.jobs = [job(1, "Water the beds", None)]
        sources.api.runs = {1: [run(n, 1, "TERMINATED", "SUCCESS", n / 40) for n in range(1, 300)]}
        sink = RunLogSink.for_project(sources.project)
        _short(sink, "spring", NOW - timedelta(days=2), "succeeded")
        sink.path.write_text(sink.path.read_text(encoding="utf-8") + "no event\n", encoding="utf-8")

    page, _ = home_opened(arrange)
    notes = _card(page, "today-notes")
    expect(notes).to_contain_text("The latest 8 of at least ")
    expect(notes).to_contain_text("Covers from 04:30: runs of Water the beds that started before may be missing.")
    expect(notes).to_contain_text("1 run log line could not be read, so a run may be missing.")
    expect(_card(page, "events").locator("li")).to_have_count(8)


def test_a_partial_day_with_nothing_in_it_is_not_an_empty_one(home_opened: HomeOpened) -> None:
    def arrange(sources: Sources) -> None:
        _nothing(sources)
        path = sources.project / DEFAULT_PATH
        path.parent.mkdir(parents=True)
        path.write_text("no event\n", encoding="utf-8")

    page, _ = home_opened(arrange)
    expect(_card(page, "today")).to_contain_text("No start or end of today was read.")
    expect(_card(page, "today")).not_to_contain_text("Nothing started")


def test_a_capped_job_list_never_says_that_no_run_is_next(home_opened: HomeOpened) -> None:
    def arrange(sources: Sources) -> None:
        sources.api.jobs = [job(n, f"Bed {n}", None) for n in range(60)]
        sources.api.runs = {n: [] for n in range(60)}

    page, _ = home_opened(arrange)
    expect(_card(page, "next-runs")).to_contain_text("No next run among the first 50 jobs.")
    expect(_card(page, "next-notes")).to_contain_text("Only the first 50 jobs were read")
    expect(_card(page, "today")).to_contain_text("No start or end of today was read.")


def test_sources_that_fail_are_named_and_no_error_text_shows_in_the_blocks(
    home_opened: HomeOpened, monkeypatch: pytest.MonkeyPatch
) -> None:
    def arrange(sources: Sources) -> None:
        monkeypatch.setattr(sources.api, "list", sources.fail)
        monkeypatch.setattr(runs_panel, "read_runs", lambda _path: sources.fail())
        sources.failing = True

    page, _ = home_opened(arrange)
    expect(_card(page, "next-runs")).to_contain_text("Jobs could not be read.")
    expect(_card(page, "today-notes").locator("li")).to_have_text(
        ["Jobs could not be read.", "Runs could not be read."]
    )
    expect(_card(page, "health")).to_contain_text("Stability could not be read.")
    for name in ("next-runs", "today", "health"):
        expect(_card(page, name)).not_to_contain_text("watering-can")
        expect(_card(page, name)).not_to_contain_text("othing")


def test_a_refresh_that_fails_after_a_good_one_keeps_the_blocks_and_says_so(
    home_opened: HomeOpened, monkeypatch: pytest.MonkeyPatch
) -> None:
    page, harness = home_opened(_busy)
    expect(_card(page, "events").locator("li")).to_have_count(4)
    sources = harness.sources
    monkeypatch.setattr(sources.api, "list", sources.fail)
    monkeypatch.setattr(runs_panel, "read_runs", lambda _path: sources.fail())
    sources.failing = True
    page.page.evaluate("() => window.dispatchEvent(new Event('portal-read-again'))")
    said = "The last read of {} failed. This is what it said at 07:00."
    expect(_card(page, "next-notes")).to_contain_text(said.format("Jobs"))
    expect(_card(page, "today-notes")).to_contain_text(said.format("Jobs"))
    expect(_card(page, "today-notes")).to_contain_text(said.format("Runs"))
    expect(_card(page, "health-notes")).to_contain_text(said.format("Stability"))
    expect(_card(page, "events").locator("li")).to_have_count(4)
    expect(_card(page, "next").locator("li")).to_have_count(2)
    expect(_card(page, "health").locator("tbody tr")).to_have_count(2)


def test_an_answer_from_before_midnight_says_nothing_of_today(home_opened: HomeOpened) -> None:
    page, _ = home_opened(_nothing, at=timedelta(hours=20))  # 03:00 the next day for the person
    expect(_card(page, "today-notes")).to_contain_text("Jobs was read last Wed 07:00, before today began.")
    expect(_card(page, "today")).to_contain_text("No start or end of today was read.")


def test_home_paints_and_the_blocks_say_not_read_yet_while_the_jobs_are_read(
    home_opened: HomeOpened, monkeypatch: pytest.MonkeyPatch
) -> None:
    release = threading.Event()

    def arrange(sources: Sources) -> None:
        _busy(sources)
        listed = sources.api.list
        monkeypatch.setattr(sources.api, "list", lambda **kw: release.wait(120) and listed(**kw))

    try:
        page, harness = _open_unsettled(home_opened, arrange)
        expect(page.locator("[data-card=stability]")).to_be_visible()  # the figures are there
        expect(page.locator("[data-test=next-runs]")).to_contain_text("Jobs has not been read yet.")
        expect(page.locator("[data-test=today-notes]")).to_contain_text("Jobs has not been read yet.")
        expect(page.locator("[data-test=events] li")).to_have_count(2)  # the runs that were read stay
        assert harness.sources.api.calls == []
    finally:
        release.set()
    expect(page.locator("[data-test=next] li")).to_have_count(2)  # it fills in when the read lands
    expect(page.locator("[data-test=events] li")).to_have_count(4)


def _open_unsettled(home_opened: HomeOpened, arrange: Callable[[Sources], None]) -> tuple[Any, NowHarness]:
    """Open Home without waiting for its queue, which waits for the jobs."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(Page, "ready", lambda _self: None)
        page, harness = home_opened(arrange)
    return page.page, harness


def _calls_of_a_press(page: Page, harness: NowHarness) -> tuple[int, ...]:
    """Read again and return how many calls each source got: the Jobs API, the warehouse and the run log."""
    before = harness.sources.reads
    done = [lambda r, end=end: r.url.endswith(end) for end in ("/api/panels", "/api/inbox")]
    with page.page.expect_response(done[0]), page.page.expect_response(done[1]):
        page.page.evaluate("() => window.dispatchEvent(new Event('portal-read-again'))")
    page.page.wait_for_load_state("networkidle")
    page.page.wait_for_timeout(1000)  # both lists of panels, the shell's and Home's, have been answered by then
    return tuple(after - was for after, was in zip(harness.sources.reads, before, strict=True))


def test_a_refresh_of_home_makes_the_calls_it_made_without_the_blocks(home_opened: HomeOpened) -> None:
    page, harness = home_opened(_busy, before=lambda h: setattr(h.front.summaries, "panels_wait", 60))
    expect(_card(page, "next").locator("li")).to_have_count(2)
    asked: list[str] = []
    page.page.on("request", lambda r: asked.append(r.url.removeprefix(harness.url)))
    with_blocks = _calls_of_a_press(page, harness)
    assert any(path.endswith("/home/now") for path in asked)
    page.page.route("**/api/panels/home/now", lambda route: route.abort())
    assert _calls_of_a_press(page, harness) == with_blocks
    assert all(with_blocks)  # the figures and the queue do read


def test_a_panel_that_is_not_set_up_is_said_quietly(home_opened: HomeOpened) -> None:
    page, _ = home_opened(config=PortalConfig())
    expect(_card(page, "next-runs")).to_contain_text("Jobs is not set up in this project.")
    expect(_card(page, "today")).to_contain_text("Nothing started or ended today in Runs.")
    expect(_card(page, "today-notes")).to_have_text("Jobs is not set up in this project.")
    expect(_card(page, "health")).to_have_count(0)


def test_a_wrong_setting_is_not_said_to_be_missing_and_its_value_is_not_repeated(home_opened: HomeOpened) -> None:
    wrong = PortalConfig(profile="free", warehouse="wh1", tables={"monitoring": {"scope": "watering can"}})
    page, _ = home_opened(config=wrong)
    expect(_card(page, "health")).to_contain_text("Stability could not be read.")
    expect(_card(page, "health")).not_to_contain_text("watering can")


def test_without_a_name_the_greeting_has_none(home_opened: HomeOpened) -> None:
    page, _ = home_opened(before=lambda h: setattr(h.front, "local", Identity("ana@example.com")))
    expect(_card(page, "greeting")).to_have_text("Good morning")


def test_blocks_that_cannot_be_loaded_say_so_and_blocks_on_screen_stay(home_opened: HomeOpened) -> None:
    page, _ = home_opened(_busy)
    expect(_card(page, "next").locator("li")).to_have_count(2)
    page.page.route("**/api/panels/home/now", lambda route: route.abort())
    page.page.evaluate("() => window.dispatchEvent(new Event('portal-read-again'))")
    expect(page.page.locator("[data-test=home]")).to_contain_text("The last read failed, so what is shown may be out")
    expect(_card(page, "next").locator("li")).to_have_count(2)
    expect(_card(page, "events").locator("li")).to_have_count(4)
    page.page.reload()
    for name, title in (("next-runs", "Jobs"), ("today-notes", "Runs"), ("health", "Stability")):
        expect(_card(page, name)).to_contain_text(f"The last answer of {title} could not be loaded.")
    expect(_card(page, "today")).not_to_contain_text("Nothing started")
