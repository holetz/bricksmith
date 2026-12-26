"""Home and the bell over panels that answer, answer nothing or cannot be read: a failed read is never "nothing"."""

# ruff: noqa: ARG002 - the fakes keep the panel signatures

from __future__ import annotations

import re
import socket
import threading
from typing import TYPE_CHECKING

import pytest
import uvicorn
from playwright.sync_api import expect

from bricksmith.portal.agent_sessions import claude, opencode
from bricksmith.portal.config import PortalConfig
from bricksmith.portal.panel import InboxItem, Panel, PortalContext, Summary
from bricksmith.portal.panels.home import PANEL as HOME
from bricksmith.portal.registry import Registry
from bricksmith.portal.server import create_portal
from bricksmith.portal.session import Session
from tests.unit.portal.browser.a11y import violations
from tests.unit.portal.browser.harness import TOKEN, Harness, Point, Warehouse
from tests.unit.portal.test_portal_sessions_adapters import write_claude

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from tests.fixtures.portal_browser import Page

PORTAL_FIXTURE = "greenhouse"  # the portal the shared ``page`` fixture signs in to
pytestmark = pytest.mark.usefixtures("greenhouse")
REASON = "the inbox failed: the workspace did not answer in time; try again"


class Bench(Panel):
    """A panel of an invented greenhouse in one state, with ``items`` waiting."""

    section, source = "work", "greenhouse log"

    def __init__(self, panel_id: str, state: str = "ok", items: int = 0) -> None:
        self.id, self.title, self.state, self.items = panel_id, panel_id.capitalize(), state, items

    def summary(self, ctx: PortalContext) -> Summary:
        return Summary(self.state, self.items, f"{self.title} looked at", self.source)

    def inbox(self, ctx: PortalContext) -> list[InboxItem]:
        return [
            InboxItem(self.id, f"{self.id}-{n}", f"Water bench {n}", "attention", since="2026-03-01")
            for n in range(self.items)
        ]


class Down(Bench):
    """A panel whose source does not answer."""

    def summary(self, ctx: PortalContext) -> Summary:
        msg = "timed out"
        raise TimeoutError(msg)

    def inbox(self, ctx: PortalContext) -> list[InboxItem]:
        msg = "timed out"
        raise TimeoutError(msg)


class Mute(Bench):
    """A panel whose summary answers while its inbox, read from another source, does not."""

    broken = True

    def inbox(self, ctx: PortalContext) -> list[InboxItem]:
        if self.broken:
            msg = "timed out"
            raise TimeoutError(msg)
        return super().inbox(ctx)


class Half(Bench):
    """A panel that read a part: its summary says so, and one item when ``named``."""

    def __init__(self, panel_id: str, items: int = 0, *, named: bool = True) -> None:
        super().__init__(panel_id, "attention" if items else "unknown", items)
        self.named = named

    def summary(self, ctx: PortalContext) -> Summary:
        return Summary(self.state, self.items, "read in part", self.source, partial=True)

    def inbox(self, ctx: PortalContext) -> list[InboxItem]:
        missing = InboxItem(self.id, "unread:vents", f"{self.title}: vents not read", "unknown", "", "", "unread")
        return [*super().inbox(ctx), *([missing] if self.named else [])]


class Greenhouse(Harness):
    """Home over the panels a test asks for."""

    def __init__(self, root: Path, panels: list[Panel]) -> None:
        project = root / "greenhouse"
        project.mkdir()
        registry = Registry.load(builtins=(), plugins=[Point(HOME), *(Point(p) for p in panels)])
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self.port = probe.getsockname()[1]
        self.url = f"http://127.0.0.1:{self.port}"
        self.session = Session(TOKEN)
        self.app = create_portal(
            registry, project=project, config=PortalConfig(refresh_seconds=600),
            allowed_hosts=(f"127.0.0.1:{self.port}",), session=self.session,
        )  # fmt: skip
        self.server = uvicorn.Server(uvicorn.Config(self.app, host="127.0.0.1", port=self.port, log_level="error"))
        self._thread = threading.Thread(target=self.server.run, daemon=True)


@pytest.fixture
def greenhouse(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[Greenhouse]:
    started = Greenhouse(tmp_path, request.param()).start()
    yield started  # type: ignore[misc]
    started.stop()


def _open_bell(page: Page, name: str) -> str:
    """Assert the bell's accessible name, open it and return the text of its menu once the items were read."""
    bell = page.page.locator("[data-test=notices]")
    expect(bell).to_have_attribute("aria-label", name)
    bell.click()
    menu = page.page.locator("[data-test=notices-menu]")
    expect(menu).not_to_contain_text("Reading what waits")
    return menu.inner_text()


@pytest.mark.parametrize("greenhouse", [lambda: [Bench("seeds"), Down("climate")]], indirect=True)
def test_a_failed_inbox_is_named_and_never_reads_as_nothing_waiting(page: Page) -> None:
    page.sign_in()
    unread = page.page.locator("[data-test=queue] [data-test=unread]")
    expect(unread).to_contain_text("1 panel could not be read")
    expect(unread).to_contain_text(f"Climate: {REASON}")
    expect(unread.locator("a")).to_have_attribute("href", "#/climate")
    expect(page.page.locator("[data-test=greeting-line]")).to_contain_text("could not be read in full")
    expect(page.page.locator("[data-test=failures-partial]")).to_be_visible()
    footer = page.page.locator("[data-test=screen-footer] [data-state]")
    expect(footer).to_have_attribute("data-state", "unknown")  # Home is no better known than what it merges
    menu = _open_bell(page, "Notices: how many wait is not known, 1 panel could not be read")
    assert f"Climate could not be read: {REASON}" in menu
    expect(page.page.locator("[data-test=notices] .top-count")).to_have_text("?")
    said = page.page.locator("body").inner_text()
    assert not re.search(r"nothing waits|no failures reported", said, re.IGNORECASE)
    for _ in range(2):
        assert violations(page.page) == []
        page.page.click("[data-test=theme]")
    page.shot("home-unread")
    assert page.console == []


@pytest.mark.parametrize("greenhouse", [lambda: [Bench("seeds", "attention", 2), Down("climate")]], indirect=True)
def test_the_items_that_were_read_stay_and_the_count_is_a_floor(page: Page) -> None:
    page.sign_in()
    expect(page.page.locator("[data-test=queue] .queue li")).to_have_count(2)
    expect(page.page.locator("[data-test=queue-count]")).to_have_text("2 of 2 read")
    expect(page.page.locator("[data-test=greeting-line]")).to_contain_text("at least 2 items wait for you")
    page.page.click("[data-test=filter-role] [data-value=approver]")
    expect(page.page.locator("[data-test=queue]")).to_contain_text("No item that was read matches the filters.")
    menu = _open_bell(page, "Notices: at least 2 items waiting, 1 panel could not be read")
    assert "Water bench 0" in menu
    assert "Climate could not be read" in menu
    assert "See everything that was read (2)" in menu
    assert page.console == []


@pytest.mark.parametrize("greenhouse", [lambda: [Bench("seeds"), Warehouse()]], indirect=True)
def test_an_inbox_read_whole_and_empty_says_that_nothing_waits(page: Page) -> None:
    page.sign_in()
    expect(page.page.locator("[data-test=greeting-line]")).to_contain_text("nothing waits for you")
    expect(page.page.locator("[data-test=queue]")).to_contain_text("Nothing waits for you.")
    expect(page.page.locator("[data-test=home]")).to_contain_text("No failures reported.")
    assert "Nothing waits for you." in _open_bell(page, "Notices: nothing waits")
    expect(page.page.locator("[data-test=screen-footer] [data-state]")).to_have_attribute("data-state", "ok")
    assert page.page.locator("[data-test=unread]").count() == 0  # a panel that is not set up is not a failed read


@pytest.mark.parametrize("greenhouse", [lambda: [Bench("seeds")]], indirect=True)
def test_an_older_answer_is_not_shown_as_the_current_one_when_the_last_read_failed(page: Page) -> None:
    page.sign_in()
    queue = page.page.locator("[data-test=queue]")
    expect(queue).to_contain_text("Nothing waits for you.")
    page.page.route("**/api/inbox", lambda route: route.fulfill(status=503, body='{"error": "the read failed"}'))
    page.page.click("[data-test=refresh]")
    expect(queue.locator("[data-test=behind]")).to_be_visible()
    expect(queue).not_to_contain_text("Nothing waits")
    expect(page.page.locator("[data-test=greeting-line]")).not_to_contain_text("nothing waits")
    expect(page.page.locator("[data-test=home] [data-test=behind]")).to_have_count(1)  # the figures were read
    page.page.route("**/api/panels", lambda route: route.fulfill(status=503, body='{"error": "the read failed"}'))
    page.page.click("[data-test=refresh]")
    expect(page.page.locator("[data-test=home] [data-test=behind]")).to_have_count(2)  # now the figures are old too
    expect(page.page.locator("[data-test=notices]")).to_have_attribute(
        "aria-label", "Notices: how many wait is not known, the last read failed"
    )


NINE = [*(f"bench{n}" for n in range(6)), "labels"]


@pytest.mark.parametrize(
    "greenhouse", [lambda: [*(Bench(n) for n in NINE), Bench("zinnias", "attention", 1), Down("zones")]], indirect=True
)
def test_an_unread_panel_comes_before_every_ok_one_and_the_rest_are_counted(page: Page) -> None:
    page.sign_in()
    cards = page.page.locator("[data-card]")
    expect(cards).to_have_count(5)
    expect(page.page.locator("[data-card=zones] [data-state]")).to_have_attribute("data-state", "unknown")
    expect(page.page.locator("[data-card=zones]")).to_contain_text("did not answer in time")
    assert [c.get_attribute("data-card") for c in cards.all()][:3] == ["zinnias", "zones", "bench0"]
    others = page.page.locator("[data-test=others]")
    expect(others).to_contain_text("4 more panels")
    expect(others.locator("[data-others=ok]")).to_contain_text("4 ✓ ok")
    links = [a.get_attribute("href") for a in others.locator("a").all()]
    assert links == ["#/bench3", "#/bench4", "#/bench5", "#/labels"]
    page.shot("home-others")
    assert violations(page.page) == []


MANY = [f"zone{n}" for n in range(6)]


@pytest.mark.parametrize("greenhouse", [lambda: [Bench("seeds"), *(Down(n) for n in MANY)]], indirect=True)
def test_an_unread_panel_left_out_of_the_figures_is_counted_as_unknown(page: Page) -> None:
    page.sign_in()
    others = page.page.locator("[data-test=others]")
    expect(others.locator("[data-others=unknown] a")).to_have_text("Zone5")
    expect(others.locator("[data-others=ok] a")).to_have_text("Seeds")


#: What the shell does when its timer fires: the same event a tab that becomes visible sends.
PERIODIC = "() => document.dispatchEvent(new Event('visibilitychange'))"


@pytest.mark.parametrize("greenhouse", [lambda: [Bench("seeds"), Mute("climate")]], indirect=True)
def test_a_panel_whose_inbox_alone_fails_is_said_everywhere(page: Page) -> None:
    page.sign_in()
    bell, count = page.page.locator("[data-test=notices]"), page.page.locator("[data-test=notices] .top-count")
    said = "Notices: how many wait is not known, 1 panel could not be read"
    expect(page.page.locator("[data-test=queue] [data-test=unread]")).to_contain_text(f"Climate: {REASON}")
    expect(bell).to_have_attribute("aria-label", said)
    expect(count).to_have_text("?")
    expect(page.page.locator("[data-test=greeting-line]")).to_contain_text("could not be read in full")
    footer = page.page.locator("[data-test=screen-footer] [data-state]")
    expect(footer).to_have_attribute("data-state", "unknown")
    page.shot("home-inbox-unread")
    page.page.click(".nav-group a[data-panel=seeds]")  # what is known to be missing is not forgotten on another screen
    expect(footer).to_have_attribute("data-state", "ok")
    expect(bell).to_have_attribute("aria-label", said)
    with page.page.expect_response("**/api/inbox"):
        page.page.evaluate(PERIODIC)
    expect(bell).to_have_attribute("aria-label", said)
    Mute.broken = False
    try:
        page.page.evaluate(PERIODIC)
        expect(bell).to_have_attribute("aria-label", "Notices: nothing waits in the panels' summaries")
        expect(count).to_have_count(0)
    finally:
        Mute.broken = True


@pytest.mark.parametrize("greenhouse", [lambda: [Bench("seeds"), Mute("climate")]], indirect=True)
def test_the_bell_says_no_more_than_the_summaries_until_the_inbox_is_read(page: Page) -> None:
    asked: list[str] = []
    page.page.on("request", lambda r: asked.append(r.url) if r.url.endswith("/api/inbox") else None)
    page.sign_in()
    page.page.goto(f"{page.portal.url}/#/seeds")
    page.page.reload()  # a page opened on another screen
    page.ready()
    asked.clear()
    bell = page.page.locator("[data-test=notices]")
    expect(bell).to_have_attribute("aria-label", "Notices: nothing waits in the panels' summaries")
    with page.page.expect_response("**/api/panels"):
        page.page.evaluate(PERIODIC)
    assert asked == []  # no screen but Home reads the inbox by itself
    bell.click()
    expect(page.page.locator("[data-test=notices-menu]")).to_contain_text(f"Climate could not be read: {REASON}")
    expect(bell).to_have_attribute("aria-label", "Notices: how many wait is not known, 1 panel could not be read")
    page.page.keyboard.press("Escape")
    expect(bell).to_have_attribute("aria-label", "Notices: how many wait is not known, 1 panel could not be read")


@pytest.mark.parametrize("greenhouse", [lambda: [Bench("seeds", "attention", 2), Half("climate", 1)]], indirect=True)
def test_an_item_that_says_not_read_makes_every_count_a_floor(page: Page) -> None:
    page.sign_in()
    said = "Notices: at least 3 items waiting, 1 panel read in part"
    bell = page.page.locator("[data-test=notices]")
    expect(page.page.locator("[data-test=greeting-line]")).to_contain_text("at least 3 items wait for you")
    expect(bell).to_have_attribute("aria-label", said)
    expect(bell.locator(".top-count")).to_have_text("3+")
    expect(page.page.locator("[data-test=queue-count]")).to_have_text("3 of 3 read")
    expect(page.page.locator("[data-test=queue] [data-test=read-in-part]")).to_have_text(
        "Read in part, so more may wait: Climate."
    )
    expect(page.page.locator("[data-card=climate]")).to_contain_text("at least 1")
    expect(page.page.locator("[data-card=seeds] [data-test=waiting]")).to_have_text("2")
    badge = page.page.locator(".nav-group a[data-panel=climate] .count")
    expect(badge).to_have_text("1+")
    expect(badge).to_have_attribute("aria-label", "at least 1 waiting for a person")
    expect(page.page.locator("[data-test=screen-footer] [data-state]")).to_have_attribute("data-state", "attention")
    menu = _open_bell(page, said)
    assert "Read in part, so more may wait: Climate." in menu
    assert "See everything that was read (3)" in menu
    assert violations(page.page) == []
    page.shot("home-read-in-part")
    page.page.keyboard.press("Escape")
    page.page.click(".nav-group a[data-panel=seeds]")
    expect(bell).to_have_attribute("aria-label", said)
    assert page.console == []


@pytest.mark.parametrize("greenhouse", [lambda: [Bench("seeds"), Half("climate", named=False)]], indirect=True)
def test_nothing_found_in_a_part_is_never_nothing_waits(page: Page) -> None:
    page.sign_in()
    queue = page.page.locator("[data-test=queue]")
    expect(queue).to_contain_text("No item was read.")
    expect(queue).to_contain_text("Read in part, so more may wait: Climate.")
    menu = _open_bell(page, "Notices: how many wait is not known, 1 panel read in part")
    expect(page.page.locator("[data-test=notices] .top-count")).to_have_text("?")
    assert "Read in part, so more may wait: Climate." in menu
    assert not re.search(r"nothing waits", page.page.locator("body").inner_text(), re.IGNORECASE)


@pytest.mark.parametrize("greenhouse", [lambda: [Bench("seeds", "attention", 1)]], indirect=True)
def test_a_list_that_fails_after_a_good_one_is_said_in_the_menu_too(page: Page) -> None:
    page.sign_in()
    expect(page.page.locator("[data-test=notices]")).to_have_attribute("aria-label", "Notices: 1 item waiting")
    page.page.route("**/api/inbox", lambda route: route.fulfill(status=503, body='{"error": "the read failed"}'))
    page.page.click("[data-test=refresh]")
    menu = _open_bell(page, "Notices: at least 1 item waiting, the last read failed")
    assert "Water bench 0" in menu
    assert "The last read failed, so this list may be out of date." in menu
    assert "See everything that was read (1)" in menu
    expect(page.page.locator("[data-test=greeting-line]")).to_contain_text("at least 1 item waits for you")


@pytest.mark.parametrize("greenhouse", [lambda: [Bench("seeds", "attention", 1)]], indirect=True)
def test_a_list_that_never_answered_leaves_the_count_of_the_summaries_as_a_floor(page: Page) -> None:
    page.page.route("**/api/inbox", lambda route: route.fulfill(status=503, body='{"error": "the read failed"}'))
    page.sign_in()
    expect(page.page.locator("[data-test=queue]")).to_contain_text("the read failed")
    expect(page.page.locator("[data-test=greeting-line]")).to_contain_text("at least 1 item waits for you")
    expect(page.page.locator("[data-test=notices]")).to_have_attribute(
        "aria-label", "Notices: at least 1 item waiting, the last read failed"
    )
    expect(page.page.locator("[data-test=screen-footer] [data-state]")).to_have_attribute("data-state", "attention")


class Slow(Bench):
    """A panel whose first summary does not end until ``gate`` opens."""

    gate = threading.Event()

    def summary(self, ctx: PortalContext) -> Summary:
        self.gate.wait(30)
        return super().summary(ctx)


@pytest.mark.parametrize("greenhouse", [lambda: [Bench("seeds", "attention", 3), Slow("climate")]], indirect=True)
def test_the_badge_is_a_floor_while_a_panel_loads(page: Page) -> None:
    Slow.gate.clear()
    try:
        page.sign_in("#/seeds")
        bell = page.page.locator("[data-test=notices]")
        expect(bell).to_have_attribute("aria-label", "Notices: at least 3 items waiting, 1 panel still loading")
        expect(bell.locator(".top-count")).to_have_text("3+")
        Slow.gate.set()
        expect(bell).to_have_attribute("aria-label", "Notices: 3 items waiting", timeout=15_000)
        expect(bell.locator(".top-count")).to_have_text("3")
    finally:
        Slow.gate.set()


@pytest.mark.parametrize("greenhouse", [lambda: [Bench("seeds", "attention", 1), Warehouse()]], indirect=True)
def test_a_panel_that_is_not_set_up_changes_neither_the_bell_nor_home(page: Page) -> None:
    page.sign_in()
    bell = page.page.locator("[data-test=notices]")
    expect(bell).to_have_attribute("aria-label", "Notices: 1 item waiting")
    expect(bell.locator(".top-count")).to_have_text("1")
    expect(page.page.locator("[data-test=greeting-line]")).to_contain_text("· 1 item waits for you")
    expect(page.page.locator("[data-test=screen-footer] [data-state]")).to_have_attribute("data-state", "attention")
    found = page.page.evaluate("async () => (await fetch('/api/summary')).json()")
    assert (found["state"], found["set_up"]) == ("attention", 1)


def _default() -> list[Panel]:
    """Every built-in panel but Home, which the portal here adds itself."""
    return [panel for panel in Registry.load(plugins=[]).panels if panel.id != "home"]


@pytest.mark.parametrize("greenhouse", [_default], indirect=True)
def test_a_project_with_nothing_configured_says_so_and_keeps_its_screens(
    page: Page, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_claude(tmp_path / "home", tmp_path / "bakery", "c1")  # only another project's session
    monkeypatch.setattr(claude, "DEFAULT_HOME", tmp_path / "home")
    monkeypatch.setattr(opencode, "DEFAULT_DB", tmp_path / "none.db")
    page.sign_in()
    expect(page.page.locator("[data-test=greeting-line]")).to_contain_text("nothing waits for you")
    expect(page.page.locator("[data-test=notices]")).to_have_attribute("aria-label", "Notices: nothing waits")
    expect(page.page.locator("[data-test=screen-footer] [data-state]")).to_have_attribute("data-state", "unknown")
    found = page.page.evaluate("async () => (await fetch('/api/summary')).json()")
    assert found["set_up"] == 0
    for panel, said in (("runs", "No run recorded yet"), ("sessions", "No agent sessions found")):
        page.page.goto(f"{page.portal.url}/#/{panel}")
        screen = page.page.locator(f"[data-test=screen][data-panel={panel}]")
        expect(screen).to_contain_text(said)
        expect(screen.locator("[data-test=unavailable]")).to_have_count(0)
    assert page.console == []
