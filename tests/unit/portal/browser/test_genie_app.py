"""The Genie screen of a Databricks App, in Chromium, over a triage that another person recorded."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
from playwright.sync_api import expect

from bricksmith.portal.genie.triage import HIDDEN, TriageStore, make_row
from bricksmith.portal.panels.genie import Genie
from bricksmith.portal.panels.home import PANEL as HOME
from bricksmith.portal.registry import Registry
from tests.unit.portal.browser.test_app_writes import _open_app, _serve_app
from tests.unit.portal.test_portal_genie import FakeApi

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

ANA, BO = "ana@example.com", "bo@example.com"  # the browser signs in as Bo
FIELDS = ("triage-note", "triage-sql", "triage-instruction")


@pytest.fixture
def triaged(tmp_path: Path) -> TriageStore:
    """A log with one triage of Ana and one of Bo."""
    store = TriageStore(tmp_path / "triage.jsonl")
    ids = {"space": "s1", "conversation": "c1", "spec": "", "decision": "backlog"}
    store.append(
        make_row(
            **ids, message="m2", cls="join", by=ANA, question="margin?", note="Ana's note",
            sql="select margin from c.s.costs", instruction="Margin is net of returns.",
        )
    )  # fmt: skip
    store.append(make_row(**ids, message="m3", cls="filter-value", by=BO, question="units?", note="Bo's own note"))
    return store


@pytest.fixture
def genie_app_url(tmp_path: Path, triaged: TriageStore) -> Iterator[str]:
    project = tmp_path / "demo-project"
    project.mkdir()
    tables = {"genie": {"triage_path": str(triaged.path)}}
    yield from _serve_app(Registry([HOME, Genie(api=FakeApi())]), project, tables)


def test_the_text_of_another_person_is_said_hidden_and_never_saved_as_ones_own(
    browser: Any,  # noqa: ANN401
    genie_app_url: str,
    triaged: TriageStore,
    tmp_path: Path,
) -> None:
    context, seen, open_at = _open_app(browser, genie_app_url, tmp_path)
    page = seen.page
    open_at("#/genie/conversations")
    page.click("[data-test=filter] button:has-text('Triaged')")
    page.click("[data-test=message][data-id=m2] button")
    detail = page.locator("[data-test=detail][data-detail=m2]")
    expect(detail.locator("[data-test=triaged]")).to_contain_text("join → backlog")
    expect(detail.locator("[data-test=hidden-text]")).to_have_text(HIDDEN)
    expect(detail.locator("[data-test=hidden-form]")).to_be_visible()
    expect(detail.locator("[data-test=triage-class]")).to_have_value("join")
    for field in FIELDS:
        expect(detail.locator(f"[data-test={field}]")).to_have_value("")
    expect(page.locator("[data-test=genie]")).not_to_contain_text("Ana's note")
    seen.shot("app-genie-hidden")

    page.click("[data-test=triage-save]")
    expect(detail.locator("[data-test=hidden-text]")).to_have_count(0)  # the latest triage is Bo's now
    saved = triaged.rows()[-1]
    assert (saved["by"], [saved[k] for k in ("note", "sql", "instruction")]) == (BO, ["", "", ""])
    assert triaged.rows()[0]["note"] == "Ana's note"

    page.click("[data-test=message][data-id=m3] button")
    mine = page.locator("[data-test=detail][data-detail=m3]")
    expect(mine.locator("[data-test=triage-note]")).to_have_value("Bo's own note")
    expect(mine.locator("[data-test=hidden-text]")).to_have_count(0)
    assert not seen.console
    context.close()


def test_the_inbox_says_why_a_question_is_not_shown(browser: Any, genie_app_url: str, tmp_path: Path) -> None:  # noqa: ANN401
    context, seen, open_at = _open_app(browser, genie_app_url, tmp_path)
    open_at("#/home")
    queue = seen.page.locator(".queue")
    expect(queue).to_contain_text("message m2 (text hidden: another person recorded it)")
    expect(queue).to_contain_text("Genie filter-value: units?")
    expect(queue).not_to_contain_text("margin?")
    seen.shot("app-genie-inbox")
    assert not seen.console
    context.close()
