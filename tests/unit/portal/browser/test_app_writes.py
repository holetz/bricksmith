"""The Tasks screens of a portal run as a Databricks App, in Chromium: no write is offered and each screen says why."""

from __future__ import annotations

import os
import socket
import threading
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import pytest
import uvicorn
from playwright.sync_api import expect

from bricksmith.app.access import Access
from bricksmith.portal.config import PortalConfig
from bricksmith.portal.panels.home import PANEL as HOME
from bricksmith.portal.panels.tasks import Tasks
from bricksmith.portal.registry import Registry
from bricksmith.portal.server import EMAIL_HEADER, TOKEN_HEADER, create_portal
from bricksmith.portal.work.refusals import APP_WRITES
from tests.fixtures.portal_browser import Page, new_context
from tests.unit.portal.browser.harness import serve
from tests.unit.portal.test_portal_tasks import FakeWork

if TYPE_CHECKING:
    from collections.abc import Iterator

    from bricksmith.portal.work import SpecDetail

SAID = APP_WRITES[0].upper() + APP_WRITES[1:]


class PlainWork(FakeWork):
    """The fake source with a problem text fit for a capture."""

    def spec(self, spec_id: str) -> SpecDetail:
        found = super().spec(spec_id)
        bodies = {
            "Problem": "Reviewers cannot see which checks ran before a release.",
            "Design": "The release page lists each check with its result and the day it ran.",
            "Discoveries": found.bodies.get("Discoveries", ""),
        }
        return replace(found, bodies=bodies)


@pytest.fixture
def app_tasks_url(tmp_path: Path) -> Iterator[str]:
    """Serve an app-mode portal over Home and Tasks on a free local port."""
    project = tmp_path / "demo-project"
    project.mkdir()
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    access = Access({"approver": ("leads",)}, groups_for=lambda _token: ["leads"])
    registry = Registry([HOME, Tasks(source=cast("Any", PlainWork()))])
    app = create_portal(
        registry, project=project, config=PortalConfig(refresh_seconds=30),
        allowed_hosts=(f"127.0.0.1:{port}",), on_behalf_of=True, access=access,
    )  # fmt: skip
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    serve(server, thread)
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(timeout=10)


def test_the_app_screens_offer_no_write_and_say_why(browser: Any, app_tasks_url: str, tmp_path: Path) -> None:  # noqa: ANN401
    context = new_context(browser)
    context.set_extra_http_headers({TOKEN_HEADER: "caller-token", EMAIL_HEADER: "bo@example.com"})
    shots = Path(os.environ.get("BRICKSMITH_SHOTS") or tmp_path)
    shots.mkdir(parents=True, exist_ok=True)
    seen = Page(context, None, shots)  # type: ignore[arg-type] - an app has no one-use link to sign in through
    page = seen.page

    def open_at(route: str) -> None:
        page.goto(f"{app_tasks_url}/{route}")
        seen.ready()

    open_at("#/tasks")
    expect(page.locator("[data-test=board-foot] [data-test=read-only]")).to_contain_text(APP_WRITES)
    expect(page.locator("[data-test=card]").first).to_be_visible()
    for control in ("[data-test=capture-open]", "[data-test=move-up]", ".nav-new"):
        expect(page.locator(control)).to_have_count(0)
    seen.shot("app-board")

    open_at("#/tasks/spec:12")
    expect(page.locator("[data-test=decision-strip]")).to_contain_text(SAID)
    expect(page.locator("[data-test=writes-off]")).to_have_count(0)  # said once
    for control in ("[data-test=approve]", "[data-test=strip-note]", "[data-test=note-form]"):
        expect(page.locator(control)).to_have_count(0)
    expect(page.locator("[data-test=decision-strip]")).not_to_contain_text("approver")
    seen.shot("app-spec")

    open_at("#/tasks/spec:11")  # approved and executing: no strip, so the reason stands where the note form is
    expect(page.locator("[data-test=writes-off]")).to_have_text(SAID)
    seen.shot("app-spec-quiet")

    open_at("#/tasks/decide")
    expect(page.locator("[data-test=decide-view] [data-test=writes-off]")).to_have_text(SAID)
    for control in ("[data-test=decide-approve]", "[data-test=decide-note]"):
        expect(page.locator(control)).to_have_count(0)
    seen.shot("app-decide")

    open_at("#/home")
    expect(page.locator(".queue li").first).to_be_visible()
    expect(page.locator("[data-test=item-action]")).to_have_count(0)
    seen.shot("app-home")
    context.close()
