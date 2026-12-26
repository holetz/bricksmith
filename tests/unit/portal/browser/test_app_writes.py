"""The screens of a portal run as a Databricks App, in Chromium: no write to the specs is offered and each says why."""

from __future__ import annotations

import datetime as dt
import json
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
from bricksmith.mlops.store import ModelStore
from bricksmith.portal.config import PortalConfig
from bricksmith.portal.models import StoreRegistry
from bricksmith.portal.panels.genie import Genie
from bricksmith.portal.panels.home import PANEL as HOME
from bricksmith.portal.panels.models import Models
from bricksmith.portal.panels.quality import Quality
from bricksmith.portal.panels.tasks import Tasks
from bricksmith.portal.registry import Registry
from bricksmith.portal.server import EMAIL_HEADER, TOKEN_HEADER, create_portal
from bricksmith.portal.work.refusals import APP_WRITES
from tests.fixtures.portal_browser import Page, new_context
from tests.unit.portal.browser.harness import serve
from tests.unit.portal.browser.test_quality import ENTRY, REVISIONS, TABLE
from tests.unit.portal.test_portal_genie import FakeApi
from tests.unit.portal.test_portal_genie import FakeWork as CaptureWork
from tests.unit.portal.test_portal_models import SCOPE, fake_client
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


def _serve_app(registry: Registry, project: Path, tables: dict[str, Any]) -> Iterator[str]:
    """Serve an app-mode portal over ``registry`` on a free local port."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    access = Access({"approver": ("leads",)}, groups_for=lambda _token: ["leads"])
    app = create_portal(
        registry, project=project, config=PortalConfig(refresh_seconds=600, tables=tables),
        allowed_hosts=(f"127.0.0.1:{port}",), on_behalf_of=True, access=access,
    )  # fmt: skip
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    serve(server, thread)
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(timeout=10)


@pytest.fixture
def app_tasks_url(tmp_path: Path) -> Iterator[str]:
    """Serve an app-mode portal over Home and Tasks."""
    project = tmp_path / "demo-project"
    project.mkdir()
    yield from _serve_app(Registry([HOME, Tasks(source=cast("Any", PlainWork()))]), project, {})


@pytest.fixture
def app_captures_url(tmp_path: Path) -> Iterator[str]:
    """Serve an app-mode portal over Genie, Models and Quality, with invented data."""
    project = tmp_path / "demo-project"
    (project / "docs").mkdir(parents=True)
    (project / "docs" / "sla.md").write_text("sla")
    (project / "ledger.json").write_text(json.dumps([{"ref": "sales_fresh", "status": "fail", "at": "2026-12-04"}]))
    (project / "revisions.json").write_text(json.dumps(REVISIONS))
    (project / "milestones.json").write_text(json.dumps([ENTRY]))
    work: Any = CaptureWork()
    registry = Registry(
        [
            Genie(api=FakeApi(), work=work),
            Models(StoreRegistry(ModelStore(fake_client())), lambda _ctx: {"churn": "attention"}, lambda _ctx: work),
            Quality(lambda _ctx: work, lambda: dt.date(2026, 12, 5)),
        ]
    )
    tables = {
        "genie": {"triage_path": str(tmp_path / "triage.jsonl")},
        "models": {"scopes": [SCOPE]},
        "quality": TABLE,
    }
    yield from _serve_app(registry, project, tables)


def _open_app(browser: Any, url: str, tmp_path: Path) -> tuple[Any, Page, Any]:  # noqa: ANN401
    """Return a context that sends the App's headers, its page and a function that opens a route."""
    context = new_context(browser)
    context.set_extra_http_headers({TOKEN_HEADER: "caller-token", EMAIL_HEADER: "bo@example.com"})
    shots = Path(os.environ.get("BRICKSMITH_SHOTS") or tmp_path)
    shots.mkdir(parents=True, exist_ok=True)
    seen = Page(context, None, shots)  # type: ignore[arg-type] - an app has no one-use link to sign in through

    def open_at(route: str) -> None:
        seen.page.goto(f"{url}/{route}")
        seen.ready()

    return context, seen, open_at


def test_the_tasks_screens_in_the_app_say_why(browser: Any, app_tasks_url: str, tmp_path: Path) -> None:  # noqa: ANN401
    context, seen, open_at = _open_app(browser, app_tasks_url, tmp_path)
    page = seen.page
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


def test_the_capture_screens_in_the_app_say_why(browser: Any, app_captures_url: str, tmp_path: Path) -> None:  # noqa: ANN401
    context, seen, open_at = _open_app(browser, app_captures_url, tmp_path)
    page = seen.page
    said = page.locator("[data-test=writes-off]")

    open_at("#/genie/conversations")
    expect(said).to_have_text(SAID)
    expect(page.locator("[data-test=genie]")).not_to_contain_text("captured as a spec")
    options = page.locator("[data-test=triage-decision] option")
    assert [o.get_attribute("value") for o in options.all()] == ["backlog", "discard"]
    seen.shot("app-genie")
    page.select_option("[data-test=triage-class]", "join")
    page.click("[data-test=triage-save]")
    expect(page.locator("[data-test=triaged]")).to_contain_text("join → backlog")

    open_at("#/models")
    expect(page.locator("[data-test=version]").first).to_be_visible()
    expect(said).to_have_text(SAID)
    expect(page.locator("[data-test=review]")).to_have_count(0)
    expect(page.locator("[data-test=models]")).not_to_contain_text("captures a spec")
    seen.shot("app-models")

    open_at("#/quality")
    for name in ("completeness", "timeliness", "traceability"):
        page.click(f"[data-test=grid-row][data-name={name}] button")
        expect(page.locator("[data-test=dimension]")).to_have_attribute("data-name", name)
        expect(page.locator("[data-test=gap]").first).to_be_visible()
        expect(said).to_have_text(SAID)  # once, however many gaps the dimension has
        expect(page.locator("[data-test=gap-spec]")).to_have_count(0)
    page.click("[data-test=grid-row][data-name=completeness] button")
    seen.shot("app-quality")
    assert not seen.console
    context.close()
