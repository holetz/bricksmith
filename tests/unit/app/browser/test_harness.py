"""The harness itself: it serves the page over the fakes, offline, and records what the page does."""

from __future__ import annotations

import time
import warnings
from typing import TYPE_CHECKING, Any

import pytest

from tests.fixtures.app_browser import Session
from tests.fixtures.browser_session import NETWORK_CHANGED, FirstRenderRetried, TransportErrorIgnored
from tests.fixtures.portal_browser import Page

if TYPE_CHECKING:
    from pathlib import Path

    from tests.unit.app.browser.harness import Harness

MODULE = "/static/js/detail.js"


def _break(session: Session, path: str, times: int, *, status: int = 0) -> list[str]:
    """Answer the first ``times`` requests of ``path`` with a reset (or ``status``); return one entry per request."""
    seen: list[str] = []

    def handle(route: Any) -> None:  # noqa: ANN401 - Playwright's route
        seen.append(route.request.url)
        if len(seen) > times:
            route.continue_()
        elif status:
            route.fulfill(status=status, body="")
        else:
            route.abort("connectionreset")

    session.page.route(f"**{path}", handle)
    return seen


def test_the_fakes_answer_the_overview_of_both_monitors(session: Session, harness: Harness) -> None:
    session.page.goto(harness.url)
    reply = session.page.request.get(f"{harness.url}/api/overview").json()["monitors"]
    assert [r["dataset"] for r in reply["stability"]] == ["orders", "customers"]
    assert {r["model_version"] for r in reply["model"]} == {"3", "2"}


def test_the_page_loads_without_a_console_error_and_can_be_photographed(session: Session, harness: Harness) -> None:
    session.page.goto(harness.url)
    session.page.wait_for_load_state("networkidle")
    session.shot("harness")
    assert session.console == []
    assert any(p.suffix == ".png" for p in session.shots.iterdir())


def test_reads_in_flight_are_counted(session: Session, harness: Harness) -> None:
    session.page.goto(harness.url)
    harness.probe.reads.clear()
    for path in ("series", "alerts", "runs"):
        session.page.evaluate("path => fetch(path)", f"/api/stability/{path}?name=orders")
    assert {"alerts", "runs", "series"} <= set(harness.probe.reads)


def test_a_module_reset_once_is_opened_again_with_a_warning_and_renders(session: Session, harness: Harness) -> None:
    seen = _break(session, MODULE, 1)
    with pytest.warns(FirstRenderRetried, match="detail.js"):
        session.open(harness.url + "/#/stability/orders/alerts")
    assert len(seen) == 2
    assert session.page.locator("[data-test=detail]").count() == 1
    assert session.console == []  # the lost attempt's console went into the warning


def test_a_module_reset_every_time_fails_at_once_with_the_evidence(session: Session, harness: Harness) -> None:
    _break(session, MODULE, 99)
    started = time.monotonic()
    with pytest.raises(pytest.fail.Exception, match=r"did not render .*detail\.js net::ERR_CONNECTION_RESET"):  # noqa: SIM117
        with pytest.warns(FirstRenderRetried):
            session.open(harness.url + "/#/stability/orders/alerts")
    assert time.monotonic() - started < 20  # decided at load, never after a selector deadline


def test_a_missing_module_fails_without_a_retry(session: Session, harness: Harness) -> None:
    seen = _break(session, MODULE, 99, status=404)
    with warnings.catch_warnings():
        warnings.simplefilter("error", FirstRenderRetried)
        with pytest.raises(pytest.fail.Exception, match=r"detail\.js 404"):
            session.open(harness.url)
    assert len(seen) == 1


def test_a_lost_stylesheet_or_read_does_not_reopen_the_page(session: Session, harness: Harness) -> None:
    sheet, read = _break(session, "/static/app.css", 99), _break(session, "/api/overview", 99)
    with warnings.catch_warnings():
        warnings.simplefilter("error", FirstRenderRetried)
        session.open(harness.url)
    assert len(sheet) == 1
    assert len(read) >= 1
    assert session.page.locator("#root > *").count() > 0


class _Page:
    """A page that only keeps the listeners the session registers, so a test can fire its events by hand."""

    def __init__(self) -> None:
        self.handlers: dict[str, Any] = {}

    def on(self, event: str, handler: Any) -> None:  # noqa: ANN401
        self.handlers[event] = handler


class _Context:
    def __init__(self) -> None:
        self.page = _Page()

    def new_page(self) -> _Page:
        return self.page


@pytest.fixture(params=[Session, Page], ids=["app", "portal"])
def stub(request: pytest.FixtureRequest, tmp_path: Path) -> tuple[Session | Page, _Page]:
    """A session of each browser harness over a page whose events the test fires."""
    context = _Context()
    return request.param(context, None, tmp_path), context.page


def _console(page: _Page, text: str, kind: str = "error") -> None:
    page.handlers["console"](type("Message", (), {"type": kind, "text": text})())


def _fail(page: _Page, url: str, error: str) -> None:
    page.handlers["requestfailed"](type("Request", (), {"method": "GET", "url": url, "failure": error})())


LINE = f"Failed to load resource: {NETWORK_CHANGED}"


def test_a_network_changed_console_error_explained_by_a_failed_request_is_left_out_with_a_warning(
    stub: tuple[Session | Page, _Page],
) -> None:
    session, page = stub
    _fail(page, "http://127.0.0.1/api/series", NETWORK_CHANGED)
    _console(page, LINE)
    with pytest.warns(TransportErrorIgnored, match="ERR_NETWORK_CHANGED"):
        assert session.console == []


def test_the_exemption_stays_as_narrow_as_one_error_per_failed_request(stub: tuple[Session | Page, _Page]) -> None:
    session, page = stub
    _console(page, LINE)  # no failed request explains it
    assert session.console == [f"error: {LINE}"]
    _fail(page, "http://127.0.0.1/api/series", NETWORK_CHANGED)
    _console(page, LINE)  # one failure explains one of the two
    _console(page, "Failed to load resource: net::ERR_CONNECTION_RESET")
    _console(page, LINE, kind="warning")
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", TransportErrorIgnored)
        assert session.console == [
            f"error: {LINE}",
            "error: Failed to load resource: net::ERR_CONNECTION_RESET",
            f"warning: {LINE}",
        ]
    _fail(page, "http://127.0.0.1/api/series", "net::ERR_CONNECTION_RESET")  # another transport error explains nothing
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", TransportErrorIgnored)
        assert len(session.console) == 3
