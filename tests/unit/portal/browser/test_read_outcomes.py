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

from bricksmith.portal.config import PortalConfig
from bricksmith.portal.panel import InboxItem, Panel, PortalContext, Summary
from bricksmith.portal.panels.home import PANEL as HOME
from bricksmith.portal.registry import Registry
from bricksmith.portal.server import create_portal
from bricksmith.portal.session import Session
from tests.unit.portal.browser.a11y import violations
from tests.unit.portal.browser.harness import TOKEN, Harness, Point, Warehouse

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


class Half(Bench):
    """A panel that read only part of what waits in it, and says so with an item of its own."""

    def summary(self, ctx: PortalContext) -> Summary:
        return Summary("unknown", 0, "part was not read", self.source, unread=True)

    def inbox(self, ctx: PortalContext) -> list[InboxItem]:
        return [InboxItem(self.id, "unread-part", "Beds: part not read", "unknown", kind="unread")]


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
    menu = _open_bell(page, "Notices: 1 panel could not be read")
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
    expect(page.page.locator("[data-test=notices]")).to_have_attribute("aria-label", "Notices: the last read failed")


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


@pytest.mark.parametrize("greenhouse", [lambda: [Half("beds")]], indirect=True)
def test_a_part_not_read_is_listed_and_never_counted_or_read_as_nothing(page: Page) -> None:
    page.sign_in()
    expect(page.page.locator("[data-test=queue] .queue li")).to_have_count(1)
    greeting = page.page.locator("[data-test=greeting-line]")
    expect(greeting).to_contain_text("what waits for you could not be read in full")
    expect(greeting).not_to_contain_text("item waits")
    assert "Beds: part not read" in _open_bell(page, "Notices: 1 panel could not be read")
    assert page.console == []
