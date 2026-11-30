"""The harness itself: it serves the page over the fakes, offline, and records what the page does."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from tests.unit.app.browser.conftest import Session
    from tests.unit.app.browser.harness import Harness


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
