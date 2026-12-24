"""The overview's queue of every dataset, and its two figures in each outcome of their read."""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING, Any

import pytest
from playwright.sync_api import expect

from bricksmith.monitor.errors import MonitorError
from bricksmith.monitor.operations import Response
from bricksmith.monitor.stability.ops import Behind

if TYPE_CHECKING:
    from playwright.sync_api import Locator

    from tests.fixtures.app_browser import Session
    from tests.unit.app.browser.harness import Harness

QUEUE = "stability/~alerts"
STOCK = "stock|age|psi|2026-01"


def _open(session: Session, harness: Harness, path: str = "") -> None:
    session.open(f"{harness.url}/?refresh=3600#/{path}")


def _two(harness: Harness) -> None:
    harness.stability.add_alert("stock", STOCK, severity="red", message="age drifted", column="age", metric="psi")


def _rows(session: Session) -> Locator:
    return session.page.locator("[data-test=alerts-table] tbody tr.pick")


def _refuse(session: Session, path: str, status: int = 502, **body: Any) -> None:  # noqa: ANN401
    answer = json.dumps({"error": "the alerts could not be read: the statement failed", **body})
    session.page.route(
        re.compile(rf"/api/{path}\b"), lambda r: r.fulfill(status=status, content_type="application/json", body=answer)
    )


# ---- the queue -------------------------------------------------------------------------------------------------------


def test_the_queue_lists_every_dataset_and_filters_and_groups_by_it(session: Session, harness: Harness) -> None:
    _two(harness)
    _open(session, harness)
    page = session.page
    tab = page.get_by_role("tab", name="Alerts (2)")  # the status rows count them before the queue is read
    expect(page.locator("[data-test=inspect]")).to_contain_text("Open alerts · 2")
    before = harness.probe.reads.count("alerts")
    tab.click()
    expect(page).to_have_url(re.compile(r"#/stability/~alerts$"))
    expect(page.get_by_role("tab", name="Alerts (3)")).to_be_focused()
    expect(_rows(session)).to_have_count(3)
    assert harness.probe.reads.count("alerts") == before + 1
    page.locator("[data-test=filter-entity]").select_option("stock")
    expect(_rows(session)).to_have_count(1)
    page.locator("[data-test=filter-entity]").select_option("")
    page.locator("[data-test=group-by]").select_option("entity")
    expect(page.locator("[data-test=group-row]")).to_have_text([re.compile("Dataset · orders"), re.compile("stock")])
    assert session.console == []


def test_one_decision_on_two_datasets_writes_one_signed_row_per_alert(session: Session, harness: Harness) -> None:
    _two(harness)
    _open(session, harness, QUEUE)
    page = session.page
    page.locator("[data-test=select-all]").click()
    page.keyboard.press("s")
    page.locator("[name=reason]").fill("known release")
    with page.expect_response(re.compile(r"/api/stability/actions$")):
        page.get_by_role("button", name="Save decision").click()
    expect(page.locator("[data-test=alerts-table] .badge", has_text="Pending")).to_have_count(3)
    written = {(d["dataset"], d["alert_id"]) for d in harness.stability.decisions}
    assert len(harness.stability.decisions) == 3
    assert ("stock", STOCK) in written
    assert {name for name, _ in written} == {"orders", "stock"}
    assert len({d["author"] for d in harness.stability.decisions}) == 1
    assert session.console == []


def test_the_panel_reads_the_dataset_of_its_own_alert(session: Session, harness: Harness) -> None:
    _two(harness)
    _open(session, harness, QUEUE)
    asked: list[str] = []
    session.page.on("request", lambda r: asked.append(r.url.split("/api/")[-1]) if "/api/" in r.url else None)
    session.page.locator(f'tr[data-id="{STOCK}"]').click()
    panel = session.page.locator("[data-test=alert-panel]")
    expect(panel).to_contain_text("No decision yet.")
    expect(panel.locator("dl")).to_contain_text("stock")
    assert sorted(asked) == ["stability/actions?name=stock", "stability/series?name=stock"]
    session.page.keyboard.press("a")
    session.page.locator("[name=reason]").fill("looking")
    session.page.keyboard.press("Enter")
    expect(panel.locator("[data-test=timeline]")).to_contain_text("looking")
    assert [(d["dataset"], d["alert_id"]) for d in harness.stability.decisions] == [("stock", STOCK)]
    panel.get_by_role("button", name="See the runs").click()
    expect(session.page).to_have_url(re.compile(r"#/stability/stock/runs$"))


def test_a_decision_somebody_else_made_first_is_said_and_shown(session: Session, harness: Harness) -> None:
    _two(harness)
    _open(session, harness, QUEUE)
    session.page.locator(f'tr[data-id="{STOCK}"]').click()
    harness.stability.decide("stock", alert_id=STOCK, action="analysis", reason="mine", author="cy@example.org")
    session.page.locator("[name=reason]").fill("late")
    session.page.keyboard.press("Enter")
    expect(session.page.locator("[data-test=notice]")).to_contain_text("a newer decision exists")
    expect(session.page.locator("[data-test=notice]")).to_contain_text("cy@example.org")
    expect(session.page.locator(f'tr[data-id="{STOCK}"]')).to_contain_text("Analysis")
    assert len(harness.stability.decisions) == 1


def _met(harness: Harness, when: str, monkeypatch: pytest.MonkeyPatch, *alerts: str) -> None:
    """Somebody else decides on ``alerts`` at ``when``, after the check of the next write and before its row."""
    real, rows = harness.stability.decide, harness.stability.decisions

    def decide(name: str, /, **fields: str) -> dict[str, Any]:
        if not rows:
            for alert in alerts:
                real(
                    alert.split("|", maxsplit=1)[0],
                    alert_id=alert,
                    action="analysis",
                    reason="r",
                    author="cy@example.org",
                )
                rows[-1]["created_at"] = when
        return real(name, **fields)

    monkeypatch.setattr(harness.stability, "decide", decide)


@pytest.mark.parametrize(
    ("when", "counts"),
    [
        ("2026-01-31T23:59:59+00:00", "Your decision is the one that counts now."),
        ("2026-02-01T00:00:01+00:00", "What counts now is Analysis by cy@example.org, not your decision."),
    ],
)
def test_a_decision_taken_at_the_same_time_is_said_with_the_one_that_counts(
    session: Session, harness: Harness, monkeypatch: pytest.MonkeyPatch, when: str, counts: str
) -> None:
    _two(harness)
    _met(harness, when, monkeypatch, STOCK)
    _open(session, harness, QUEUE)
    session.page.locator(f'tr[data-id="{STOCK}"]').click()
    session.page.locator("[name=reason]").fill("known")
    session.page.keyboard.press("Enter")
    notice = session.page.locator("[data-test=notice]")
    expect(notice).to_contain_text("another decision on the same alert was written at the same time")
    expect(notice).to_contain_text(f"{STOCK}: Analysis by cy@example.org. {counts}")
    expect(session.page.locator("[data-test=timeline] li")).to_have_count(2)  # both rows stay
    expect(session.page.get_by_role("button", name="Save decision")).to_be_enabled()
    session.page.locator("[name=reason]").fill("again")
    session.page.keyboard.press("Enter")
    expect(notice).to_have_text("")


def test_a_bulk_decision_names_three_of_the_alerts_somebody_else_decided_on(
    session: Session, harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness.stability.seed("stock", 4)
    ids = [f"stock|{'amount|psi' if n % 2 else 'age|mean'}|bulk-{n:03d}" for n in range(4)]
    _met(harness, "2026-02-01T00:00:01+00:00", monkeypatch, *ids)
    _open(session, harness, QUEUE)
    session.page.locator("[data-test=select-all]").click()
    session.page.locator("[name=reason]").fill("known")
    session.page.keyboard.press("Enter")
    notice = session.page.locator("[data-test=notice]")
    expect(notice).to_contain_text("other decisions on 4 of the alerts were written at the same time")
    expect(notice).to_contain_text("And 1 alert more")
    assert len(harness.stability.decisions) == 10


def test_a_second_look_that_failed_is_said_beside_the_written_decision(
    session: Session, harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    real, rows = harness.stability.actions, harness.stability.decisions

    def actions(name: str | None = None, /) -> list[dict[str, Any]]:
        if rows:
            msg = "the warehouse is stopped at https://ana:hunter2@garden.example"
            raise MonitorError(msg)
        return real(name)

    monkeypatch.setattr(harness.stability, "actions", actions)
    _open(session, harness, QUEUE)
    _rows(session).first.click()
    session.page.locator("[name=reason]").fill("known")
    session.page.keyboard.press("Enter")
    notice = session.page.locator("[data-test=notice]")
    expect(notice).to_contain_text("Your decision was written. It could not be read whether somebody else decided")
    expect(notice).not_to_contain_text("hunter2")
    assert len(rows) == 1


def test_the_queue_of_the_models_is_the_same_page(session: Session, harness: Harness) -> None:
    _open(session, harness, "model")
    session.page.get_by_role("tab", name="Alerts", exact=True).click()
    expect(session.page.get_by_role("tab", name="Alerts (1)")).to_be_visible()
    expect(session.page.locator("[data-test=alerts-table] th").nth(2)).to_contain_text("Model")
    session.page.locator("[name=reason]").fill("known")
    _rows(session).first.click()
    with session.page.expect_response(re.compile(r"/api/model/action$")):
        session.page.get_by_role("button", name="Save decision").click()
    expect(session.page.locator("[data-test=alerts-table] .badge", has_text="Pending")).to_have_count(1)
    assert harness.model.decisions[0]["model"] == "churn"


def test_an_empty_queue_says_none_and_a_failed_one_never_does(session: Session, harness: Harness) -> None:
    harness.stability._alerts.clear()  # noqa: SLF001 - a test's own empty queue
    _open(session, harness, QUEUE)
    page = session.page
    expect(page.locator("[data-test=alerts-table]")).to_have_text("No open alert.")
    expect(page.get_by_role("tab", name="Alerts (0)")).to_be_visible()
    _refuse(session, "stability/alerts")
    page.get_by_role("button", name="Refresh").click()
    expect(page.locator("[data-test=alerts] [data-test=stale]")).to_contain_text("the statement failed")
    expect(page.locator("[data-test=alerts-table]")).to_have_text("The alerts could not be read.")
    expect(page.get_by_role("tab", name="Alerts (not read)")).to_be_visible()
    page.reload()
    expect(page.locator("[data-test=alerts]")).to_contain_text("Could not be read")
    expect(page.get_by_text("No open alert")).to_have_count(0)


def test_the_queue_opens_when_the_status_cannot_be_read(session: Session, harness: Harness) -> None:
    _refuse(session, "overview")
    _open(session, harness)
    session.page.get_by_role("tab", name="Alerts (not read)").click()
    expect(_rows(session)).to_have_count(2)


def test_the_timeline_says_when_older_decisions_were_left_out(session: Session, harness: Harness) -> None:
    harness.stability.actions_cut = ("2026-01-20T00:00:00+00:00", False)
    _open(session, harness, QUEUE)
    _rows(session).first.click()
    panel = session.page.locator("[data-test=alert-panel]")
    expect(panel.locator("[data-test=decisions-cut]")).to_contain_text("Only the decisions written since")
    expect(panel.locator("[data-test=timeline]")).to_have_text("No decision among the ones that were read.")


# ---- the figures -----------------------------------------------------------------------------------------------------


def _figure(session: Session, name: str, value: str, unit: str) -> None:
    card = session.page.locator(f"[data-test={name}]")
    expect(card.locator(".kpi-value")).to_have_text(value)
    expect(card.locator(".kpi-unit")).to_have_text(unit)


def _about(session: Session, name: str, text: str) -> None:
    """The text behind a figure is hidden until a person opens it, from the keyboard too."""
    said = session.page.locator(f"[data-test={name}-about]")
    expect(said).to_be_hidden()
    session.page.locator("[data-test=figures-about] summary").focus()
    session.page.keyboard.press("Enter")
    expect(said).to_be_visible()
    expect(said).to_contain_text(text)


SPAN = "first decided on in the last 90 days"
MEDIAN = "The median wait from the run that first saw an alert to its first decision, over the"


@pytest.mark.parametrize(
    ("found", "value", "unit", "about"),
    [
        (Response(12, 3), "3", "days, median of 12 alerts", f"{MEDIAN} 12 alerts {SPAN}."),
        (Response(5, 1, 1), "1", "day, median of 5 alerts", "1 more has no known first date and is left out."),
        (Response(6, 0, 4), "0", "days, median of 6 alerts", "4 more have no known first date and are left out."),
        (Response(4), "—", "4 alerts, it needs 5", f"4 alerts {SPAN}; a median needs 5."),
        (Response(0), "—", "none decided in 90 days", f"No alert was {SPAN}."),
        (Response(0, None, 9), "—", "no known first date", f"9 alerts {SPAN}, with no known first date."),
        (Response(started=False), "—", "after the next run", "The next run starts to keep the date"),
    ],
)
def test_the_response_time_says_what_is_behind_it(  # noqa: PLR0913 - one per case of the table
    session: Session, harness: Harness, *, found: Response, value: str, unit: str, about: str
) -> None:
    harness.stability.answered = harness.model.answered = found
    for path in ("", "model"):
        _open(session, harness, path)
        _figure(session, "response-time", value, unit)
        _about(session, "response-time", about)


LATE = ({"name": "orders", "periods": 2}, {"name": "stock", "periods": 1})
BACK = "Each run looks back max_periods periods (36 by default), so a longer gap counts only up to there."
AFTER = "known only after the next run."


@pytest.mark.parametrize(
    ("found", "value", "unit", "about"),
    [
        (Behind(3, LATE, 4, 2), "3", "in 2 datasets", "Behind: orders (2), stock (1). " + BACK),
        (Behind(3, LATE, 4, 2), "3", "in 2 datasets", "2 datasets declare no cadence."),
        (Behind(3, LATE, 4, 0, 1), "at least 3", "in 2 datasets", f"1 dataset {AFTER}"),
        (Behind(0, (), 4, 1), "0", "4 datasets on time", "1 dataset declares no cadence."),
        (Behind(0, (), 1, 0, 2), "—", "after the next run", f"2 datasets {AFTER}"),
        (Behind(0, (), 0, 3), "—", "no cadence declared", "3 datasets declare no cadence."),
        (Behind(), "—", "no dataset has run", "No dataset has run."),
        (Behind(started=False), "—", "after the next run", "Known after the next run of each dataset."),
    ],
)
def test_the_periods_behind_say_what_is_not_counted(  # noqa: PLR0913 - one per case of the table
    session: Session, harness: Harness, *, found: Behind, value: str, unit: str, about: str
) -> None:
    harness.stability.late = found
    _open(session, harness)
    _figure(session, "periods-behind", value, unit)
    _about(session, "periods-behind", about)


@pytest.mark.parametrize(("read", "card"), [("response", "response-time"), ("behind", "periods-behind")])
def test_a_figure_that_was_not_read_says_why_and_shows_no_earlier_number(
    session: Session, harness: Harness, read: str, card: str
) -> None:
    _open(session, harness)
    expect(session.page.locator(f"[data-test={card}] .kpi-value")).not_to_have_text("…")
    _refuse(session, f"stability/{read}", error="it could not be read: the statement failed")
    session.page.get_by_role("button", name="Refresh").click()
    for again in (True, False):
        _figure(session, card, "not read", "the reason is below")
        expect(session.page.locator(f"[data-test={card}-error]")).to_contain_text("the statement failed")
        if again:
            session.page.reload()


ROWS = """() => { const rows = new Map(); const lines = [];
  for (const card of document.querySelectorAll('[data-test=figures] .kpi')) {
    const top = Math.round(card.getBoundingClientRect().top); rows.set(top, (rows.get(top) || 0) + 1);
    const unit = card.querySelector('.kpi-unit');
    if (unit) lines.push([unit.textContent, Math.round(unit.getBoundingClientRect().height / 17)]); }
  return { rows: [...rows.values()], lines }; }"""


def test_the_figures_are_one_row_of_short_lines_and_no_card_is_alone(session: Session, harness: Harness) -> None:
    harness.stability.answered = harness.model.answered = Response(1240, 12, 41)
    harness.stability.late = Behind(12, LATE, 4, 14, 6)
    page = session.page
    for path, labels in (
        ("", ["Datasets monitored", "Critical", "Attention", "Periods behind schedule", "Time to first decision"]),
        ("model", ["Metrics judged", "Latest period", "Metrics without a rule", "Time to first decision"]),
    ):
        _open(session, harness, path)
        expect(page.locator("[data-test=response-time] .kpi-value")).to_have_text("12")
        shown = page.locator("[data-test=figures] .kpi-label").all_text_contents()
        assert shown == labels + (["Last run"] if not path else [])
        page.set_viewport_size({"width": 1440, "height": 900})
        found = page.evaluate(ROWS)
        assert found["rows"] == [len(shown)]
        assert [text for text, lines in found["lines"] if lines != 1] == []
        for width in (1180, 980, 760, 560, 400):
            page.set_viewport_size({"width": width, "height": 900})
            assert min(page.evaluate(ROWS)["rows"]) > 1, (path, width)


def test_each_figure_is_one_more_read_of_a_refresh(session: Session, harness: Harness) -> None:
    for path, added in (("", ["behind", "response"]), ("model", ["response"])):
        _open(session, harness, path)
        expect(session.page.locator("[data-test=response-time] .kpi-value")).to_have_text("3")
        session.page.wait_for_load_state("networkidle")
        asked: list[str] = []
        session.page.on("request", lambda r, asked=asked: asked.append(r.url) if "/api/" in r.url else None)
        with session.page.expect_response(re.compile("/response$")):
            session.page.get_by_role("button", name="Refresh").click()
        new = sorted(u.rsplit("/", 1)[-1] for u in asked if u.endswith(("/response", "/behind")))
        assert new == added
