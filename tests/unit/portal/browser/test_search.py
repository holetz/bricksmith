"""The palette's specs, jobs and datasets and the account button in Chromium, over the real panels' kept answers."""

from __future__ import annotations

import os
import re
import socket
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import unquote

import pytest
import uvicorn
from playwright.sync_api import expect

from bricksmith.app.access import Identity
from bricksmith.portal.config import PortalConfig
from bricksmith.portal.server import create_portal
from bricksmith.portal.session import Session
from bricksmith.portal.work.models import SpecSummary
from tests.fixtures.portal_browser import Page, new_context
from tests.unit.portal.browser.harness import TOKEN, Harness
from tests.unit.portal.test_portal_find import SECRET, Kept
from tests.unit.portal.test_portal_home_now import CONFIG
from tests.unit.portal.test_portal_jobsource import job

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

MARKUP = '<img src=x onerror="document.title=1">Sift the soil'
RTL = "\u05de\u05d6\u05e8\u05e2 seeds"
ODD = "seeds/lots~50%"


class SearchHarness(Harness):
    """The portal with Home, Tasks, Jobs, Runs and Stability over the counted sources."""

    def __init__(self, root: Path, monkeypatch: pytest.MonkeyPatch, config: PortalConfig) -> None:
        """Build the app over ``root`` for one local person."""
        project = root / "seed-bank"
        project.mkdir()
        self.sources = Kept(project, monkeypatch, config)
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
        self.front.local = Identity("amoss", name="Ana Moss")
        self.front.summaries.panels_wait = 60
        self.server = uvicorn.Server(uvicorn.Config(self.app, host="127.0.0.1", port=self.port, log_level="error"))
        self._thread = threading.Thread(target=self.server.run, daemon=True)


type Opened = Callable[..., tuple[Page, SearchHarness]]


@pytest.fixture
def palette_on(browser: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Opened]:  # noqa: ANN401
    """Serve the portal after ``arrange`` set its sources, and sign in on Help, which reads nothing."""
    profiles = tmp_path / "databrickscfg"
    profiles.write_text("[free]\nhost = https://seeds.invalid\n", encoding="utf-8")
    monkeypatch.setenv("DATABRICKS_CONFIG_FILE", str(profiles))
    ends: list[Callable[[], None]] = []

    def go(
        arrange: Callable[[Kept], object] = lambda _s: None,
        *,
        config: PortalConfig = CONFIG,
        before: Callable[[SearchHarness], object] = lambda _h: None,
        settle: bool = True,
    ) -> tuple[Page, SearchHarness]:
        harness = SearchHarness(tmp_path, monkeypatch, config)
        arrange(harness.sources)
        before(harness)
        harness.start()
        ends.append(harness.stop)
        context = new_context(browser, viewport={"width": 1440, "height": 900})
        ends.append(context.close)
        page = Page(context, harness, Path(os.environ.get("BRICKSMITH_SHOTS") or tmp_path))
        page.sign_in()
        if settle:  # a source held on purpose keeps the queue's request open
            page.page.wait_for_load_state("networkidle")
        return page, harness

    yield go
    for end in reversed(ends):
        end()


def _search(page: Page, text: str) -> Any:  # noqa: ANN401 - a Playwright locator
    palette = page.page.locator("[data-test=palette]")
    if not palette.count():
        page.page.keyboard.press("Control+k")
    expect(page.page.locator("[data-test=palette-pending]")).to_have_count(0)
    palette.locator("input").fill(text)
    return palette


def _named(palette: Any, kind: str) -> Any:  # noqa: ANN401
    return palette.locator(f"[role=group][data-kind={kind}] li strong")


def _seeds(sources: Kept) -> None:
    sources.specs.rows = [SpecSummary("7", "Label the seed drawers"), SpecSummary("12", "Dry the pods")]
    sources.api.jobs = [job(1, "Sow the seed trays", None)]
    sources.api.runs = {1: []}
    sources.datasets = [{"dataset": "seed_lots", "status": "green", "open_alerts": 0, "domain": "Vault"}]


def test_each_kind_is_found_and_opened_from_the_keyboard(palette_on: Opened) -> None:
    page, _ = palette_on(_seeds)
    palette = _search(page, "  SEED  ")
    expect(_named(palette, "specs")).to_have_text(["Label the seed drawers"])
    expect(_named(palette, "jobs")).to_have_text(["Sow the seed trays"])
    expect(_named(palette, "datasets")).to_have_text(["seed_lots"])
    expect(palette.locator(".palette-head")).to_have_text(["Open specs", "Jobs", "Monitored datasets"])
    expect(palette.locator("[data-test=palette-note]")).to_have_count(0)
    page.shot("search")
    field = palette.locator("input")
    expect(field).to_have_attribute("aria-activedescendant", "palette-0")
    for n in (1, 2, 2):
        page.page.keyboard.press("ArrowDown")
        expect(field).to_have_attribute("aria-activedescendant", f"palette-{n}")
    page.page.keyboard.press("ArrowUp")
    page.page.keyboard.press("Enter")
    expect(page.page).to_have_url(re.compile(r"#/jobs/1$"))
    expect(page.page.locator("[data-test=palette]")).to_have_count(0)
    _search(page, "#12")
    page.page.keyboard.press("Enter")
    expect(page.page).to_have_url(re.compile(r"#/tasks/spec%3A12$"))
    _search(page, "seed_lots")
    page.page.keyboard.press("Enter")
    expect(page.page).to_have_url(re.compile(r"#/stability/seed_lots~series$"))


def test_typing_sends_no_request_and_asks_no_source(palette_on: Opened) -> None:
    page, harness = palette_on(_seeds)
    before = harness.sources.all_reads
    assert all(before)  # the Jobs API, the warehouse, the run log and the specs were read for the panel list
    asked: list[str] = []
    page.page.on("request", lambda r: asked.append(r.url.removeprefix(harness.url)))
    palette = _search(page, "")
    assert asked == ["/api/find"]
    palette.locator("input").press_sequentially("seed drawers")
    expect(_named(palette, "specs")).to_have_count(1)
    page.page.wait_for_timeout(500)
    assert asked == ["/api/find"]
    assert harness.sources.all_reads == before


def test_nothing_matches_only_when_every_kind_was_read_whole(palette_on: Opened) -> None:
    page, _ = palette_on(_seeds)
    palette = _search(page, "tractor")
    expect(palette.locator("li")).to_have_text(["Nothing matches."])
    expect(palette.locator("[data-test=palette-note]")).to_have_count(0)
    page.page.keyboard.press("Enter")
    expect(palette).to_have_count(1)  # nothing to open


def test_a_kind_not_set_up_says_so_at_the_end_with_a_link_the_keyboard_reaches(palette_on: Opened) -> None:
    page, _ = palette_on(_seeds, config=PortalConfig())
    palette = _search(page, "tractor")
    expect(palette.locator("li")).to_have_text(["Nothing matches in what was searched."])
    notes = palette.locator("[data-test=palette-note]")
    expect(notes).to_have_text(
        ["Jobs are not set up in this project. Open Jobs", "Datasets are not set up in this project. Open Stability"]
    )
    page.shot("search-unread")
    page.page.keyboard.press("Tab")
    expect(notes.nth(0).locator("a")).to_be_focused()
    page.page.keyboard.press("Tab")
    page.page.keyboard.press("Tab")
    expect(palette.locator("input")).to_be_focused()  # round again: the dialog traps focus
    page.page.keyboard.press("Shift+Tab")
    expect(notes.nth(1).locator("a")).to_be_focused()
    page.page.keyboard.press("Enter")
    expect(page.page).to_have_url(re.compile(r"#/stability$"))
    expect(page.page.locator("[data-test=palette]")).to_have_count(0)


def test_a_failed_read_and_a_wrong_setting_are_said_without_their_values(
    palette_on: Opened, monkeypatch: pytest.MonkeyPatch
) -> None:
    wrong = PortalConfig(profile="free", warehouse="wh1", tables={"monitoring": {"scope": SECRET}})
    page, _ = palette_on(lambda s: (_seeds(s), monkeypatch.setattr(s.api, "list", s.fail)), config=wrong)
    palette = _search(page, "seed")
    expect(_named(palette, "specs")).to_have_count(1)  # what was read stays
    expect(palette.locator("[data-test=palette-note]")).to_have_text(
        ["Jobs could not be read. Open Jobs", "Datasets were not read: a setting is wrong. Open Stability"]
    )
    expect(palette).not_to_contain_text(SECRET)


def test_a_read_that_fails_after_a_good_one_keeps_the_names_and_says_so(
    palette_on: Opened, monkeypatch: pytest.MonkeyPatch
) -> None:
    page, harness = palette_on(_seeds)
    sources = harness.sources
    monkeypatch.setattr(sources.api, "list", sources.fail)
    sources.failing = sources.specs.failing = True
    with page.page.expect_response(lambda r: r.url.endswith("/api/panels")):
        page.page.evaluate("() => window.dispatchEvent(new Event('portal-read-again'))")
    page.page.wait_for_load_state("networkidle")
    palette = _search(page, "seed")
    expect(palette.locator("li")).to_have_count(3)
    expect(palette.locator("[data-test=palette-note]")).to_contain_text(
        [f"The last read of {noun} failed" for noun in ("open specs", "jobs", "datasets")]
    )


def test_a_kind_still_being_read_says_so_and_fills_in(palette_on: Opened, monkeypatch: pytest.MonkeyPatch) -> None:
    release = threading.Event()

    def arrange(sources: Kept) -> None:
        _seeds(sources)
        listed = sources.api.list
        monkeypatch.setattr(sources.api, "list", lambda **kw: release.wait(120) and listed(**kw))

    try:
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(Page, "ready", lambda _self: None)
            page, _ = palette_on(arrange, before=lambda h: setattr(h.front.summaries, "panels_wait", 0.1), settle=False)
        palette = _search(page, "seed")
        expect(palette.locator("[data-test=palette-note]")).to_contain_text(["Jobs were not read yet."])
        expect(palette.locator("li")).not_to_have_count(0)
    finally:
        release.set()
    expect(_named(palette, "jobs")).to_have_count(1, timeout=60_000)  # the pending summaries are asked again


def test_a_search_that_cannot_be_asked_says_so_and_keeps_the_screens(palette_on: Opened) -> None:
    page, _ = palette_on(_seeds)
    page.page.route("**/api/find", lambda route: route.abort())
    page.page.keyboard.press("Control+k")
    palette = page.page.locator("[data-test=palette]")
    expect(palette.locator("[data-test=palette-pending]")).to_have_text(
        "Specs, jobs and datasets could not be searched."
    )
    palette.locator("input").fill("jobs")
    expect(_named(palette, "screens")).to_have_text(["Jobs"])
    palette.locator("input").fill("seed")
    expect(palette.locator("li")).to_have_text(["Nothing matches in what was searched."])


def test_sixty_matches_are_cut_and_counted_and_a_capped_list_is_a_floor(palette_on: Opened) -> None:
    def arrange(sources: Kept) -> None:
        sources.specs.rows = [SpecSummary(str(n), f"Bed {n}") for n in range(60)]
        sources.api.jobs = [job(n, f"Bed {n}", None) for n in range(60)]
        sources.api.runs = {n: [] for n in range(60)}

    page, _ = palette_on(arrange)
    palette = _search(page, "bed")
    expect(_named(palette, "specs")).to_have_count(8)
    expect(_named(palette, "jobs")).to_have_count(8)
    expect(palette.locator("[data-test=palette-more]")).to_have_text(
        ["60 open specs match; the first 8 are shown.", "At least 50 jobs match; the first 8 are shown."]
    )
    expect(palette.locator("[data-test=palette-note]")).to_contain_text(["Only the first 50 jobs were read."])
    for _ in range(15):
        page.page.keyboard.press("ArrowDown")
    expect(palette.locator("li.active")).to_be_in_viewport()


def test_names_from_the_platform_are_text_and_an_odd_id_reaches_its_link(palette_on: Opened) -> None:
    def arrange(sources: Kept) -> None:
        sources.specs.rows = [SpecSummary("1", MARKUP), SpecSummary("2", "   "), SpecSummary("3", RTL + " x" * 200)]
        sources.datasets = [{"dataset": ODD, "status": "green", "open_alerts": 0, "domain": '"Vault" <b>'}]

    page, _ = palette_on(arrange)
    palette = _search(page, "sift")
    expect(_named(palette, "specs")).to_have_text([MARKUP])
    expect(palette.locator("img")).to_have_count(0)
    _search(page, "seeds")
    expect(_named(palette, "specs")).to_have_count(1)
    assert palette.evaluate("(e) => e.scrollWidth <= e.clientWidth")
    _search(page, "#2")
    expect(_named(palette, "specs")).to_have_text(["(no name)"])
    _search(page, "lots~50%")
    expect(palette.locator("[data-kind=datasets] .menu-age")).to_have_text('"Vault" <b>')
    page.page.keyboard.press("Enter")
    expect(page.page.locator("[data-test=palette]")).to_have_count(0)
    assert unquote(page.page.url.split("#/stability/")[1]) == f"{ODD}~series"
    assert page.page.title() != "1"


def test_the_account_button_opens_the_name_the_profile_and_how_the_portal_reads(palette_on: Opened) -> None:
    page, _ = palette_on()
    button = page.page.locator("[data-test=account]")
    expect(button).to_have_text("AM")
    expect(button).to_have_attribute("aria-label", "Account of Ana Moss")
    expect(page.page.locator("[data-test=account-menu]")).to_have_count(0)
    button.focus()
    page.page.keyboard.press("Enter")
    menu = page.page.locator("[data-test=account-menu]")
    expect(menu.locator("[data-test=account-name]")).to_have_text("Ana Moss")
    expect(menu.locator("[data-test=account-profile]")).to_have_text("free")
    expect(menu.locator("[data-test=account-reads]")).to_have_text("With its own identity")
    expect(menu.locator("img, a, button")).to_have_count(0)
    page.shot("account")
    page.page.keyboard.press("Escape")
    expect(menu).to_have_count(0)
    expect(button).to_be_focused()
    button.click()
    page.page.locator("[data-test=screen] h1").click()
    expect(menu).to_have_count(0)


@pytest.mark.parametrize(
    ("who", "initials", "shown"),
    [
        (Identity("maria.del_campo@example.com"), "MC", "maria.del_campo@example.com"),
        (Identity("amoss", name="<b>\u00e9va</b> \u00d8rn"), "B\u00d8", "<b>\u00e9va</b> \u00d8rn"),
        (Identity("amoss", name="   "), "A", "amoss"),
    ],
)
def test_without_a_name_the_login_stands_for_it(palette_on: Opened, who: Identity, initials: str, shown: str) -> None:
    page, _ = palette_on(before=lambda h: setattr(h.front, "local", who))
    expect(page.page.locator("[data-test=account]")).to_have_text(initials)
    page.page.locator("[data-test=account]").click()
    expect(page.page.locator("[data-test=account-name]")).to_have_text(shown)


def test_a_wrong_profile_is_said_and_not_repeated(palette_on: Opened) -> None:
    page, _ = palette_on(config=PortalConfig(profile=SECRET))
    page.page.locator("[data-test=account]").click()
    profile = page.page.locator("[data-test=account-profile]")
    expect(profile).to_have_text("A wrong setting: check [portal] profile")


def test_an_account_that_cannot_be_read_says_so_and_is_read_again_on_the_next_press(palette_on: Opened) -> None:
    page, _ = palette_on()
    page.page.route("**/api/account", lambda route: route.abort())
    page.page.reload()
    page.ready()
    button = page.page.locator("[data-test=account]")
    expect(button).to_have_attribute("aria-label", "Account")
    button.click()
    menu = page.page.locator("[data-test=account-menu]")
    expect(menu).to_have_text("Your account could not be read.")
    button.click()
    page.page.unroute("**/api/account")
    button.click()
    expect(menu.locator("[data-test=account-name]")).to_have_text("Ana Moss")


def test_on_behalf_of_the_person_does_not_claim_every_screen(palette_on: Opened) -> None:
    page, _ = palette_on()
    answer = {"name": "", "login": "ana@example.com", "profile": {"state": "unset"}, "on_behalf_of": True}
    page.page.route("**/api/account", lambda route: route.fulfill(json=answer))
    page.page.reload()
    page.ready()
    page.page.locator("[data-test=account]").click()
    expect(page.page.locator("[data-test=account-profile]")).to_have_text("Not set")
    expect(page.page.locator("[data-test=account-reads]")).to_contain_text("where a screen supports it")


def test_a_name_that_is_not_well_formed_text_breaks_nothing(palette_on: Opened) -> None:
    def arrange(sources: Kept) -> None:
        sources.datasets = [{"dataset": "lot\ud800", "status": "green", "open_alerts": 0, "domain": "Vault"}]

    page, _ = palette_on(arrange)
    palette = _search(page, "lot")
    expect(_named(palette, "datasets")).to_have_count(1)
    assert page.console == []


def test_a_search_read_that_fails_after_a_good_one_keeps_the_results_and_says_so(palette_on: Opened) -> None:
    page, _ = palette_on(_seeds)
    palette = _search(page, "seed")
    expect(palette.locator("li")).to_have_count(3)
    page.page.route("**/api/find", lambda route: route.abort())
    page.page.evaluate("() => window.dispatchEvent(new Event('portal-read-again'))")
    expect(palette.locator("[data-test=palette-behind]")).to_have_text(
        "The last search read failed, so results may be out of date."
    )
    expect(palette.locator("li")).to_have_count(3)
