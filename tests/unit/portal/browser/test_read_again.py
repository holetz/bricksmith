""" "Read again" in the browser: a press goes past the server's cache once, the periodic refresh stays on it."""

# ruff: noqa: ARG002 - the fakes keep the panel signatures

from __future__ import annotations

import socket
import threading
from typing import TYPE_CHECKING, Any

import pytest
import uvicorn
from playwright.sync_api import expect

from bricksmith.app.cache import ReadCache
from bricksmith.portal.config import PortalConfig
from bricksmith.portal.panel import Panel, PortalContext, Summary
from bricksmith.portal.registry import Registry
from bricksmith.portal.server import create_portal
from bricksmith.portal.session import Session
from tests.unit.portal.browser.harness import TOKEN, Harness, Point

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from playwright.sync_api import Request

    from tests.fixtures.portal_browser import Page

PORTAL_FIXTURE = "counted_portal"  # the portal the shared ``page`` fixture signs in to
HEADER = "x-read-again"
SCREEN = """
import { html, useResource, ResourceView, Behind } from "/static/js/kit.js";
export default function Counted({ panel, tick }) {
  const rows = useResource(`/api/panels/${panel.id}/rows`, tick);
  const more = useResource(`/api/panels/${panel.id}/more`, tick);
  const show = (d) => html`<b>${d.n}</b>`;
  return html`<section class="card"><${Behind} resources=${[rows, more]} />
    <p data-test="rows"><${ResourceView} resource=${rows}>${show}<//></p>
    <p data-test="more"><${ResourceView} resource=${more}>${show}<//></p></section>`;
}
"""


class Counted(Panel):
    """A panel with no cache version whose reads say how many times they ran."""

    title, section, source = "Counted", "engineering", "fake"

    def __init__(self, panel_id: str, screen: Path) -> None:
        self.id, self.title, self.screen = panel_id, panel_id.capitalize(), screen
        self.calls = {"rows": 0, "more": 0}

    def summary(self, ctx: PortalContext) -> Summary:
        return Summary("ok", text="counted", source=self.source)

    def _count(self, name: str) -> dict[str, int]:
        self.calls[name] += 1
        return {"n": self.calls[name]}

    def reads(self) -> dict[str, Any]:
        return {name: lambda _ctx, _query, name=name: self._count(name) for name in self.calls}


class CountedHarness(Harness):
    """Two counted panels behind the read cache ``bricksmith portal serve`` uses."""

    def __init__(self, root: Path) -> None:
        project, screen = root / "demo-project", root / "counted.js"
        project.mkdir()
        screen.write_text(SCREEN, encoding="utf-8")
        self.first, self.second = Counted("first", screen), Counted("second", screen)
        registry = Registry.load(builtins=(), plugins=[Point(self.first), Point(self.second)])
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self.port = probe.getsockname()[1]
        self.url = f"http://127.0.0.1:{self.port}"
        self.session = Session(TOKEN)
        self.app = create_portal(
            registry, project=project, config=PortalConfig(refresh_seconds=600),
            allowed_hosts=(f"127.0.0.1:{self.port}",), session=self.session, cache=ReadCache(),
        )  # fmt: skip
        self.server = uvicorn.Server(uvicorn.Config(self.app, host="127.0.0.1", port=self.port, log_level="error"))
        self._thread = threading.Thread(target=self.server.run, daemon=True)


@pytest.fixture
def counted_portal(tmp_path: Path) -> Iterator[CountedHarness]:
    started = CountedHarness(tmp_path).start()
    yield started  # type: ignore[misc]
    started.stop()


#: What the shell does when its timer fires: the same event a tab that becomes visible sends.
PERIODIC = "() => document.dispatchEvent(new Event('visibilitychange'))"


def test_a_press_reads_the_source_again_and_the_periodic_refresh_does_not(page: Page) -> None:
    page.sign_in("#/first")
    rows, more = page.page.locator("[data-test=rows] b"), page.page.locator("[data-test=more] b")
    expect(rows).to_have_text("1")
    expect(more).to_have_text("1")
    sent: list[tuple[str, str | None]] = []

    def note(request: Request) -> None:
        if "/api/panels" in request.url:
            sent.append((request.url.rsplit("/", 1)[-1], request.headers.get(HEADER)))

    page.page.on("request", note)
    with page.page.expect_response(lambda r: r.url.endswith("/first/more")):
        page.page.evaluate(PERIODIC)
    assert sent
    assert {mark for _, mark in sent} == {None}
    expect(rows).to_have_text("1")  # the refresh was answered from the cache
    sent.clear()
    page.page.click("[data-test=refresh]")
    expect(rows).to_have_text("2")
    expect(more).to_have_text("2")
    marks = {mark for name, mark in sent if name in {"rows", "more", "panels"}}
    assert len(marks) == 1  # one press, one id
    assert None not in marks
    sent.clear()
    with page.page.expect_response(lambda r: r.url.endswith("/first/more")):
        page.page.evaluate(PERIODIC)
    assert {mark for _, mark in sent} == {None}
    portal: Any = page.portal
    assert portal.first.calls == {"rows": 2, "more": 2}
    assert page.console == []


def test_a_panel_opened_after_the_press_is_read_as_usual(page: Page) -> None:
    page.sign_in("#/first")
    expect(page.page.locator("[data-test=rows] b")).to_have_text("1")
    page.page.click("[data-test=refresh]")
    expect(page.page.locator("[data-test=rows] b")).to_have_text("2")
    marks: list[str | None] = []
    page.page.on("request", lambda r: marks.append(r.headers.get(HEADER)) if "/second/" in r.url else None)
    page.page.click(".nav-group a[data-panel=second]")
    expect(page.page.locator("[data-test=rows] b")).to_have_text("1")
    assert set(marks) == {None}


def test_the_button_of_the_notice_reads_the_source_again(page: Page) -> None:
    page.sign_in("#/first")
    rows = page.page.locator("[data-test=rows] b")
    expect(rows).to_have_text("1")
    failure = '{"error": "the read failed"}'
    page.page.route("**/first/rows", lambda route: route.fulfill(status=503, body=failure))
    page.page.evaluate(PERIODIC)
    behind = page.page.locator("[data-test=behind]")
    expect(behind).to_be_visible()
    page.page.unroute("**/first/rows")
    behind.locator("button").click()
    expect(rows).to_have_text("2")
    expect(behind).to_have_count(0)
