"""The Quality screen in Chromium over a synthetic declaration: the grid, the evidence, a gap turned into a spec."""

from __future__ import annotations

import datetime as dt
import json
import socket
import threading
from typing import TYPE_CHECKING, Any

import pytest
import uvicorn
from playwright.sync_api import expect

from bricksmith.portal.config import PortalConfig
from bricksmith.portal.panels.home import PANEL as HOME
from bricksmith.portal.panels.quality import Quality
from bricksmith.portal.registry import Registry
from bricksmith.portal.server import create_portal
from bricksmith.portal.session import Session
from tests.fixtures.portal_browser import Page, new_context
from tests.unit.portal.browser.harness import TOKEN, Harness
from tests.unit.portal.test_portal_models import FakeWork

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from playwright.sync_api import Browser

    from bricksmith.portal.panel import Panel

TABLE: dict[str, Any] = {
    "dimensions": ["completeness", "timeliness", "traceability"],
    "ledger": "ledger.json",
    "deadlines": {"sales": "2026-12-01"},
    "evidence": [
        {"id": "c1", "dimension": "completeness", "kind": "check", "ref": "no_nulls", "dataset": "sales"},
        {"id": "t1", "dimension": "timeliness", "kind": "freshness", "ref": "sales_fresh", "max_age_days": 2},
        {"id": "d1", "dimension": "timeliness", "kind": "document", "ref": "docs/sla.md"},
    ],
    "revisions": "revisions.json",
    "milestones": "milestones.json",
    "deliveries": [
        {"period": "2026-10", "milestone": "published", "deadline": "2026-11-05"},
        {"period": "2026-11", "milestone": "published", "deadline": "2026-12-03"},
    ],
}
REVISIONS = [
    {"table": "sales", "period": "2026-11", "value": 200, "version": 7, "at": "2026-12-01"},
    {"table": "sales", "period": "2026-11", "value": 210, "version": 9, "at": "2026-12-04"},
    {"table": "visits", "period": "2026-11", "value": 40, "version": 2, "at": "2026-12-01"},
]
ENTRY = {
    "period": "2026-10", "milestone": "published", "action": "declare", "author": "ops", "evidence": "figures checked",
    "at": dt.datetime(2026, 11, 4, 9, tzinfo=dt.UTC).timestamp(), "entry_id": "e1", "undoes": "",
}  # fmt: skip


class Point:
    def __init__(self, panel: Panel) -> None:
        self.name = panel.id
        self.panel = panel

    def load(self) -> Panel:
        return self.panel


class QualityHarness(Harness):
    """The portal with only the quality panel, over a synthetic project and an in-memory work source."""

    def __init__(self, root: Path, *more: Panel) -> None:
        self.work = FakeWork()
        project = self.project = root / "demo-project"
        (project / "docs").mkdir(parents=True)
        (project / "docs" / "sla.md").write_text("sla")
        (project / "ledger.json").write_text(json.dumps([{"ref": "sales_fresh", "status": "fail", "at": "2026-12-04"}]))
        (project / "revisions.json").write_text(json.dumps(REVISIONS))
        (project / "milestones.json").write_text(json.dumps([ENTRY]))
        work: Any = self.work
        panel = Quality(lambda _ctx: work, lambda: dt.date(2026, 12, 5))
        registry = Registry.load(builtins=(), plugins=[Point(p) for p in (panel, *more)])
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self.port = probe.getsockname()[1]
        self.url = f"http://127.0.0.1:{self.port}"
        self.session = Session(TOKEN)
        hosts = (f"127.0.0.1:{self.port}", f"localhost:{self.port}")
        config = PortalConfig(refresh_seconds=600, tables={"quality": TABLE})
        self.app = create_portal(registry, project=project, config=config, allowed_hosts=hosts, session=self.session)
        self.server = uvicorn.Server(uvicorn.Config(self.app, host="127.0.0.1", port=self.port, log_level="error"))
        self._thread = threading.Thread(target=self.server.run, daemon=True)


PORTAL_FIXTURE = "quality_portal"  # the portal the shared ``page`` fixture signs in to


@pytest.fixture
def quality_portal(tmp_path: Path) -> Iterator[QualityHarness]:
    started = QualityHarness(tmp_path).start()
    yield started  # type: ignore[misc]
    started.stop()


def test_grid_evidence_and_a_gap_turned_into_a_spec(page: Page) -> None:
    page.sign_in("#/quality")
    page.page.wait_for_selector("[data-test=grid-row]")
    rows = {
        r.get_attribute("data-name"): r.get_attribute("data-state")
        for r in page.page.locator("[data-test=grid-row]").all()
    }
    assert rows == {"completeness": "missing", "timeliness": "failing", "traceability": "uncovered"}
    assert (
        "failing" in page.page.locator("[data-test=grid-row][data-name=timeliness]").inner_text()
    )  # a word, not color
    figures = page.page.locator("[data-test=counts] .kpi-value")
    expect(figures).to_have_text(["0", "3", "1", "1"])
    # the first dimension with a gap is open beside the table
    expect(page.page.locator("[data-test=dimension]")).to_have_attribute("data-name", "completeness")
    expect(page.page.locator("[data-test=evidence][data-id=c1] [data-test=overdue]")).to_have_count(1)
    page.shot("quality-grid")

    page.page.locator("[data-test=gap][data-id=c1] [data-test=gap-spec]").click()
    page.page.wait_for_selector("[data-test=gap-note]:has-text('spec #301')")
    portal: Any = page.portal
    assert portal.work.calls[0][0] == "Close the completeness gap: no_nulls"

    page.page.click("[data-test=grid-row][data-name=timeliness] button")
    expect(page.page.locator("[data-test=evidence][data-id=d1] [data-test=source]")).to_have_text(
        "docs/sla.md", use_inner_text=True
    )
    expect(page.page.locator("[data-test=gap][data-id=d1]")).to_have_count(0)
    page.page.click("[data-test=grid-row][data-name=traceability] button")
    page.page.locator("[data-test=gap][data-kind=uncovered] [data-test=gap-spec]").click()
    page.page.wait_for_selector("[data-test=gap][data-kind=uncovered] [data-test=gap-note]:has-text('spec #301')")
    assert portal.work.calls[1][0] == "Cover the traceability quality dimension"
    # the answer of the first gap is still there, so it is not captured twice by changing rows
    page.page.click("[data-test=grid-row][data-name=completeness] button")
    expect(page.page.locator("[data-test=gap][data-id=c1] [data-test=gap-spec]")).to_be_disabled()
    page.page.click("[data-test=filter] [data-value=gaps]")
    expect(page.page.locator("[data-test=grid-row]")).to_have_count(3)
    assert page.console == []


def test_revision_and_delivery_measures(page: Page) -> None:
    page.sign_in("#/quality")
    page.page.wait_for_selector("[data-test=revision]")
    changed = {
        r.get_attribute("data-table"): r.get_attribute("data-changed")
        for r in page.page.locator("[data-test=revision]").all()
    }
    assert changed == {"sales": "true", "visits": "false"}
    sales = page.page.locator("[data-test=revision][data-table=sales]")
    expect(sales.locator("[data-test=deviation]")).to_have_text("revised 10", use_inner_text=True)
    assert "5.0%" in sales.inner_text()
    states = {
        r.get_attribute("data-period"): r.get_attribute("data-state")
        for r in page.page.locator("[data-test=delivery]").all()
    }
    assert states == {"2026-10": "on_time", "2026-11": "overdue"}
    overdue = page.page.locator("[data-test=delivery][data-period='2026-11']")
    assert "overdue" in overdue.inner_text()  # a word, not color
    expect(overdue.locator("[data-test=uncaused]")).to_have_count(1)
    page.shot("quality-measures")
    assert page.console == []


def test_a_declared_milestones_file_that_is_not_there_measures_no_delivery(
    page: Page, quality_portal: QualityHarness
) -> None:
    (quality_portal.project / "milestones.json").unlink()
    page.sign_in("#/quality")
    rows = page.page.locator("[data-test=delivery]")
    expect(rows).to_have_count(2)
    expect(rows).to_contain_text(["not measured", "not measured"], use_inner_text=True)
    expect(page.page.locator("[data-test=deliveries]")).to_contain_text("the milestones file was not found")
    expect(page.page.locator("[data-test=counts]")).not_to_contain_text("Deliveries late")
    page.shot("quality-unmeasured")
    assert page.console == []


def test_a_milestones_file_that_cannot_be_parsed_is_an_error_that_says_why(
    page: Page, quality_portal: QualityHarness
) -> None:
    (quality_portal.project / "milestones.json").write_text("[")
    page.sign_in("#/quality")
    rows = page.page.locator("[data-test=delivery]")
    expect(rows).to_contain_text(["not measured", "not measured"], use_inner_text=True)
    expect(page.page.locator("[data-test=unmeasured]")).to_have_text("the milestones file is not valid JSON")
    expect(page.page.locator("[data-test=deliveries]")).not_to_contain_text("overdue")
    expect(page.page.locator("[data-test=counts]")).not_to_contain_text("Deliveries late")
    page.shot("quality-unparsable")
    assert page.console == []


def test_a_ledger_that_cannot_be_parsed_is_not_an_empty_one(page: Page, quality_portal: QualityHarness) -> None:
    for name in ("ledger.json", "revisions.json"):
        (quality_portal.project / name).write_text("[")
    page.sign_in("#/quality")
    expect(page.page.locator("[data-test=ledger-unread]")).to_contain_text("is not valid JSON")
    expect(page.page.locator("[data-test=no-revisions]")).to_have_text(
        "The revision ledger is not valid JSON, so no published value was read."
    )
    first = page.page.locator("[data-test=grid-row]").first
    expect(first).to_have_attribute("data-state", "unread")
    expect(first).not_to_contain_text("0/")
    counts = page.page.locator("[data-test=counts]")
    expect(counts).not_to_contain_text("Proven dimensions")
    expect(counts).to_contain_text("at least 1")
    expect(counts).not_to_contain_text("evidence gap")
    expect(page.page.locator("[data-test=evidence]").first).to_contain_text("not read")
    page.shot("quality-ledgers-unread")


def test_a_refresh_that_fails_says_the_figures_are_old(page: Page) -> None:
    page.sign_in("#/quality")
    page.page.wait_for_selector("[data-test=grid-row]")
    page.page.route("**/api/panels/quality/grid", lambda r: r.fulfill(status=503, json={"error": "source down"}))
    page.page.click("[data-test=refresh]")
    expect(page.page.locator("[data-test=behind]")).to_contain_text("may be out of date")
    expect(page.page.locator("[data-test=grid-row]")).to_have_count(3)


def test_ledger_rows_that_cannot_be_read_are_named_on_the_grid(page: Page, quality_portal: QualityHarness) -> None:
    rows = [
        {"ref": "no_nulls", "status": "pass", "at": "2026-12-04"},
        {"ref": "no_nulls", "status": "fail", "at": "4 Dec"},
        {"ref": "sales_fresh", "status": "pass", "at": "2026-12-04"},
        {"status": "pass"},
    ]
    (quality_portal.project / "ledger.json").write_text(json.dumps(rows))
    page.sign_in("#/quality")
    expect(page.page.locator("[data-test=ledger-rows-unread]")).to_have_text("2 rows could not be read")
    expect(page.page.locator("[data-test=grid]")).to_contain_text("ledger.json · 2 rows could not be read")
    first = page.page.locator("[data-test=grid-row]").first
    expect(first).to_have_attribute("data-state", "unread")
    counts = page.page.locator("[data-test=counts]")
    expect(counts).to_contain_text("every evidence passes in the rows that were read")
    expect(counts).to_contain_text("at least 1")
    expect(page.page.locator("[data-test=evidence]").first).to_contain_text(
        "1 row of the outcomes ledger for it could not be read"
    )
    page.shot("quality-ledger-rows-unread")
    assert page.console == []


FAILED_AND_BAD = [
    {"ref": "no_nulls", "status": "fail", "at": "2026-12-04"},
    {"ref": "no_nulls", "status": "pass", "at": "5 Dec"},
    {"ref": "sales_fresh", "status": "pass", "at": "2026-12-04"},
]


def test_a_failure_beside_an_unreadable_row_stays_failing_with_its_note(
    page: Page, quality_portal: QualityHarness
) -> None:
    (quality_portal.project / "ledger.json").write_text(json.dumps(FAILED_AND_BAD))
    page.sign_in("#/quality")
    cell = page.page.locator("[data-test=evidence]").first
    expect(cell).to_have_attribute("data-state", "failing")
    expect(cell).to_contain_text(
        "the last outcome that was read is a failure; 1 row of the outcomes ledger for it could not be read"
    )
    expect(cell.locator("[data-test=gap-spec]")).to_be_visible()
    assert page.console == []


def test_home_says_critical_for_a_failure_beside_an_unreadable_row(browser: Browser, tmp_path: Path) -> None:
    harness = QualityHarness(tmp_path, HOME)
    portal = harness.start()
    try:
        (harness.project / "ledger.json").write_text(json.dumps(FAILED_AND_BAD))
        context = new_context(browser)
        page = Page(context, portal, tmp_path)
        page.sign_in()
        expect(page.page.locator("[data-test=screen-footer] [data-state]")).to_have_attribute("data-state", "critical")
        context.close()
    finally:
        portal.stop()
