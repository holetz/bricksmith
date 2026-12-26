"""What the monitoring screens say of a reading: the latest one, as measured, and never a figure nobody read."""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING, Any

import pytest
from playwright.sync_api import expect

from bricksmith.monitor.settings import SETTINGS_COLUMNS
from tests.fixtures.app_browser import Session
from tests.fixtures.browser_session import wait_for_charts

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from tests.unit.app.browser.harness import Fake, Harness

SAO_PAULO = "America/Sao_Paulo"
LIMITS = {"green_limit": 0.1, "red_limit": 0.25}


def _point(period: str, value: float | None, light: str, **fields: Any) -> dict[str, Any]:  # noqa: ANN401
    return {"dataset": "orders", "period": period, "column": "amount", "metric": "psi", "segment": "", "value": value,
            "light": light, **LIMITS, **fields}  # fmt: skip


def _serve(fake: Fake, points: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(fake, "series", lambda _name, **_filters: [dict(p) for p in points])


def _open(session: Session, harness: Harness, path: str = "") -> None:
    session.open(f"{harness.url}/?refresh=3600#/{path}")


def _refresh(session: Session) -> None:
    session.page.get_by_role("button", name="Refresh").click()


def _refuse(session: Session, path: str) -> None:
    """Answer ``path`` with a failure from now on."""
    session.page.route(
        re.compile(rf"/api/{path}\b"),
        lambda route: route.fulfill(
            status=502, content_type="application/json", body=json.dumps({"error": "the warehouse is stopped"})
        ),
    )


# ---- the refresh -----------------------------------------------------------------------------------------------------


def _worse(fake: Fake, entity: str, **alert: str) -> None:
    """Three new critical alerts of ``entity``, counted by the status row too."""
    for n in range(3):
        fake.add_alert(entity, f"{entity}|amount|psi|new-{n}", severity="red", message=f"new {n}", **alert)
    fake.judge(0, open_alerts=5)


def test_a_refresh_brings_the_side_card_with_the_key_figures(session: Session, harness: Harness) -> None:
    page = session.page
    _open(session, harness)
    side = page.locator("[data-test=inspect]")
    expect(side).to_contain_text("Open alerts · 2")
    page.evaluate(
        """() => { window.flashes = 0; new MutationObserver(() => {
          window.flashes += document.querySelectorAll('[data-test=inspect] .skeleton').length;
        }).observe(document.querySelector('#root'), { childList: true, subtree: true }); }"""
    )
    _worse(harness.stability, "orders")
    _refresh(session)
    expect(page.get_by_role("tab", name="Alerts (5)")).to_be_visible()
    expect(side).to_contain_text("Open alerts · 5")
    assert page.evaluate("window.flashes") == 0
    assert session.console == []


def test_a_refresh_keeps_the_row_on_screen_and_the_focus_when_the_order_changes(
    session: Session, harness: Harness
) -> None:
    page = session.page
    _open(session, harness)
    side = page.locator("[data-test=inspect]")
    expect(side.locator("h3")).to_have_text("orders")  # the worst one, nobody picked it
    card = page.locator("[data-test=status-card]").filter(has_text="orders")
    card.focus()
    harness.stability.judge(0, status="green")
    harness.stability.judge(1, status="red")
    _refresh_with_the_timer(session)
    expect(page.locator("[data-test=status-card]").first).to_contain_text("customers")
    expect(side.locator("h3")).to_have_text("orders")
    expect(card).to_be_focused()


def _refresh_with_the_timer(session: Session) -> None:
    """Refresh as the page does when its tab is shown again: no control takes the focus."""
    session.page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")


def test_a_refresh_brings_the_alerts_and_the_metrics_of_the_model_overview(
    session: Session, harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    page = session.page
    _open(session, harness, "model")
    page.locator("[data-test=status-card]").filter(has_text="v3").click()
    count = page.locator("[data-test=model-alerts] h2")
    expect(count).to_have_text("Open alerts · 1")
    _worse(harness.model, "churn", model_version="3")
    point = {"model": "churn", "model_version": "3", "monitoring_period": "2026-02", "metric": "gini", "value": 0.4}
    _serve(harness.model, [{**point, "light": "green"}], monkeypatch)
    _refresh(session)
    expect(count).to_have_text("Open alerts · 4")
    expect(page.locator("[data-test=metrics] tbody tr")).to_have_text([re.compile("gini")])


# ---- a series that starts later than its history ---------------------------------------------------------------------


@pytest.mark.parametrize("path", ["", "stability/orders/series", "model", "model/churn/series"])
def test_a_cut_series_says_where_it_starts(session: Session, harness: Harness, path: str) -> None:
    harness.stability.cut = harness.model.cut = ("2025-02", False)
    _open(session, harness, path)
    expect(session.page.locator("[data-test=series-cut]")).to_have_text(
        "The series starts in 2025-02: older periods were left out."
    )


def test_a_whole_series_says_nothing_of_a_cut(session: Session, harness: Harness) -> None:
    _open(session, harness, "stability/orders/series")
    expect(session.page.locator("[data-test=latest-reading]")).to_be_visible()
    expect(session.page.locator("[data-test=series-cut]")).to_have_count(0)


def test_the_counts_of_a_partial_period_are_a_floor(session: Session, harness: Harness) -> None:
    harness.model.cut = ("2026-01", True)
    _open(session, harness, "model")
    figures = session.page.locator("[data-test=figures] .kpi")
    expect(figures.filter(has_text="Metrics judged").locator(".kpi-value")).to_have_text("at least 2")
    # a floor of zero proves nothing
    expect(figures.filter(has_text="Metrics without a rule").locator(".kpi-value")).to_have_text("—")
    expect(session.page.locator("[data-test=series-cut]")).to_contain_text("only its worst ones are here")


# ---- a history of marks that starts later --------------------------------------------------------------------------

SINCE = "2025-04-02T12:00:00+00:00"
MARK = {"dataset": "orders", "mark": "accepted", "reason": "known promotion", "author": "seed@example.org",
        "valid_until": "", "segment": "", "column": "", "metric": ""}  # fmt: skip


@pytest.mark.parametrize("path", ["stability/orders/marks", "stability/orders/series"])
def test_marks_that_were_cut_say_since_when_they_were_read(session: Session, harness: Harness, path: str) -> None:
    page = session.page
    harness.stability.marks_held = [{**MARK, "mark_id": f"m{n}", "period": f"2025-{n:02d}"} for n in range(1, 7)]
    harness.stability.marks_cut = (SINCE, False)
    _open(session, harness, path)
    note = page.locator("[data-test=marks-cut]")
    expect(note).to_have_text(
        re.compile(r"^Only the marks written since .*2025.* were read: an older one may still be in force\.$")
    )
    expect(note.locator("time")).to_have_attribute("title", SINCE)
    expect(page.locator("#tab-marks")).to_have_text("Marks (at least 6)")
    if path.endswith("series"):
        expect(page.get_by_role("button", name="See the 6 that were read")).to_be_visible()
    assert session.console == []


@pytest.mark.parametrize("path", ["stability/orders/marks", "stability/orders/series"])
def test_a_cut_read_with_no_mark_in_force_never_says_that_there_is_none(
    session: Session, harness: Harness, path: str
) -> None:
    page = session.page
    harness.stability.marks_held = []
    harness.stability.marks_cut = (SINCE, True)
    _open(session, harness, path)
    expect(page.locator("[data-test=marks-cut]")).to_contain_text("only a part of them is here, and no older one.")
    expect(page.get_by_text("No mark that was read is in force.")).to_be_visible()
    expect(page.get_by_text("No mark in force.")).to_have_count(0)
    expect(page.locator("#tab-marks")).to_have_text("Marks")


@pytest.mark.parametrize("path", ["stability/orders/marks", "stability/orders/series"])
def test_a_whole_read_of_the_marks_says_nothing_of_a_cut(session: Session, harness: Harness, path: str) -> None:
    page = session.page
    harness.stability.marks_held = []
    _open(session, harness, path)
    expect(page.get_by_text("No mark in force.")).to_be_visible()
    expect(page.locator("[data-test=marks-cut]")).to_have_count(0)


# ---- the light in words ----------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("points", "said"),
    [
        (
            [("2025-12", 1.01, "no_rule"), ("2026-01", 1.01, "no_rule")],
            "Latest reading, period 2026-01: 1.01, no rule.",
        ),
        ([("2025-12", 0.05, "green"), ("2026-01", None, "no_data")], "Latest reading, period 2026-01: —, no data."),
        ([("2025-12", 0.3, "red"), ("2026-01", 0.05, "green")], "Latest reading, period 2026-01: 0.05, inside green."),
        (
            [("2025-11", 0.3, "red"), ("2025-12", None, "no_data"), ("2026-01", 0.2, "yellow")],
            "Latest reading, period 2026-01: 0.2, in yellow, 2 judged periods in a row outside green.",
        ),
    ],
)
def test_the_latest_reading_says_its_light_and_only_green_is_inside_green(
    session: Session,
    harness: Harness,
    monkeypatch: pytest.MonkeyPatch,
    points: list[tuple[str, float | None, str]],
    said: str,
) -> None:
    _serve(harness.stability, [_point(*p) for p in points], monkeypatch)
    _open(session, harness, "stability/orders/series")
    expect(session.page.locator("[data-test=latest-reading]")).to_contain_text(said)


def test_a_run_that_reaches_the_start_of_a_cut_series_is_a_floor(
    session: Session, harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    _serve(harness.stability, [_point(p, 0.3, "red") for p in ("2025-12", "2026-01")], monkeypatch)
    harness.stability.cut = ("2025-12", False)
    _open(session, harness, "stability/orders/series")
    expect(session.page.locator("[data-test=latest-reading]")).to_contain_text("at least 2 judged periods in a row")


# ---- the scale of the limits -----------------------------------------------------------------------------------------

KS = {"model": "churn", "model_version": "3", "monitoring_period": "2026-01", "metric": "ks",
      "family": "discrimination", "value": 0.32, "direction": "lower", "green_limit": -0.15, "red_limit": -0.3,
      "light": "yellow", "limit_kind": "relative", "limit_reference": "development",
      "compared_value": "-0.2"}  # fmt: skip
CONTROL = {"metric": "gini", "limit_kind": "control", "limit_reference": "", "direction": "both", "green_limit": 2,
           "red_limit": 3, "light": "red"}  # fmt: skip
NOT_STORED = "the judged value was not stored"
RULE_KS = "green from -0.15 · red below -0.3"


@pytest.mark.parametrize(
    ("fields", "value", "rule"),
    [
        ({}, "-0.2 relative change from development · measured 0.32", RULE_KS),
        ({"limit_reference": "out_of_time"}, "-0.2 relative change from out of time · measured 0.32", RULE_KS),
        (
            {**CONTROL, "compared_value": 3.4},
            "3.4 standard deviations from the baseline mean · measured 0.32",
            "green within 2 · red beyond 3",
        ),
        # the judged value was not stored: an infinite distance, a missing baseline or a table older than the column
        (
            {**CONTROL, "compared_value": None},
            "0.32 as measured",
            f"green within 2 · red beyond 3 in standard deviations from the baseline mean; {NOT_STORED}",
        ),
        (
            {"compared_value": None, "value": None, "light": "no_data"},
            "—",
            f"{RULE_KS} in relative change from development; {NOT_STORED}",
        ),
        ({"limit_kind": "absolute", "green_limit": 0.4, "red_limit": 0.3, "compared_value": 0.32}, "0.32",
         "green from 0.4 · red below 0.3"),
        ({"limit_kind": None, "green_limit": 0.4, "red_limit": 0.3, "compared_value": None}, "0.32",
         "green from 0.4 · red below 0.3"),
        ({"limit_kind": "", "green_limit": None, "red_limit": None, "light": "no_rule"}, "0.32", "no rule"),
    ],
)  # fmt: skip
def test_the_model_overview_shows_a_metric_on_the_scale_of_its_limits(  # noqa: PLR0913, PLR0917 - a fixture and a case
    session: Session, harness: Harness, monkeypatch: pytest.MonkeyPatch, fields: dict[str, Any], value: str, rule: str
) -> None:
    _serve(harness.model, [{**KS, **fields}], monkeypatch)
    _open(session, harness, "model")
    cells = session.page.locator("[data-test=metrics] tbody tr td")
    expect(cells.nth(1)).to_have_text(value, use_inner_text=True)
    expect(cells.nth(4)).to_have_text(rule, use_inner_text=True)
    assert session.console == []


DRAWN = """() => {
  const chart = window.echarts.getInstanceByDom(document.querySelector('[data-test=chart], [data-test=series] .chart'));
  return chart.getOption().series.map((s) => [s.name, s.data.map((d) => (d && typeof d === 'object' ? d.value : d))]);
}"""
SCALE = "relative change from development"


def _ks(period: str, compared: float | None, **fields: Any) -> dict[str, Any]:  # noqa: ANN401
    band = {"trend_lower": 0.3, "trend_upper": 0.4}
    return {
        **KS,
        "column": "",
        "segment": "",
        "monitoring_period": period,
        "compared_value": compared,
        **band,
        **fields,
    }


def test_the_detail_of_a_model_draws_the_judged_value_beside_its_limits(
    session: Session, harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    _serve(harness.model, [_ks("2025-12", -0.1, light="green"), _ks("2026-01", -0.2)], monkeypatch)
    _open(session, harness, "model/churn/series")
    page = session.page
    expect(page.locator("[data-test=latest-reading]")).to_contain_text("-0.2, in yellow (measured 0.32)")
    expect(page.locator("[data-test=series] [data-test=scale-note]")).to_contain_text(f"are the {SCALE}")
    wait_for_charts(page, "[data-test=series]")
    drawn = dict(page.evaluate(DRAWN))
    assert drawn["Ks"] == [-0.1, -0.2]
    assert drawn["Red limit"] == [-0.3, -0.3]
    assert "Trend band" not in drawn  # the band is of the measured value
    row = page.locator("[data-test=columns-table] tbody tr").first
    expect(row).to_contain_text("measured 0.32")
    expect(row).to_contain_text("in the band")  # judged on the measured value
    page.locator("[data-test=chart-table-toggle]").first.click()
    expect(page.locator("[data-test=chart-table] tbody tr").last).to_contain_text(SCALE)
    assert session.console == []


def test_the_detail_of_a_model_never_draws_a_limit_beside_a_value_it_did_not_judge(
    session: Session, harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    _serve(harness.model, [_ks("2025-12", None), _ks("2026-01", -0.2)], monkeypatch)
    _open(session, harness, "model/churn/series")
    page = session.page
    expect(page.locator("[data-test=latest-reading]")).to_contain_text("0.32, in yellow")
    expect(page.locator("[data-test=series] [data-test=scale-note]")).to_contain_text("they are not drawn")
    wait_for_charts(page, "[data-test=series]")
    drawn = dict(page.evaluate(DRAWN))
    assert drawn["Ks"] == [0.32, 0.32]
    assert not {"Red limit", "Green limit"} & set(drawn)
    expect(page.locator("[data-test=columns-table] tbody tr").first).to_contain_text("as measured")


SCALED = "async ([points, as]) => (await import('/static/js/readings.js')).scaled(points, as)"


def test_a_series_that_changed_its_kind_of_limit_is_drawn_as_measured(session: Session, harness: Harness) -> None:
    _open(session, harness)
    absolute = {"limit_kind": "absolute", "green_limit": 0.4, "red_limit": 0.3, "compared_value": 0.32}
    first, last = session.page.evaluate(SCALED, [[_ks("2025-12", 0.32, **absolute), _ks("2026-01", -0.2)], False])
    assert (first["value"], first["red_limit"], first.get("scale")) == (0.32, 0.3, None)
    assert (last["value"], last["red_limit"], last["unjudged"]) == (0.32, None, True)
    plain = [_ks("2026-01", 0.32, **absolute)]
    assert session.page.evaluate(SCALED, [plain, False]) == plain
    [kept] = session.page.evaluate(SCALED, [[_ks("2026-01", -0.2)], True])
    assert (kept["value"], kept["red_limit"]) == (0.32, None)
    ruleless = _ks("2025-11", None, limit_kind="", green_limit=None, red_limit=None)
    shown = session.page.evaluate(SCALED, [[ruleless, _ks("2026-01", -0.2)], False])
    assert [p["value"] for p in shown] == [
        None,
        -0.2,
    ]  # a period no rule judged leaves a gap, not a value of another scale


OVERLAY = """async ([body, points]) => (await import('/static/js/settings-preview.js'))
  .overlayOf('limits', 'ks', body, {preview: {changes: []}}, points)"""


@pytest.mark.parametrize(
    ("body", "stored", "value", "limits"),
    [
        ({"kind": "relative", "green": -0.1, "red": -0.2}, -0.2, -0.2, {"green": -0.1, "red": -0.2}),
        ({"kind": "relative", "green": -0.1, "red": -0.2}, None, 0.32, None),
        ({"kind": "control", "green": 2, "red": 3}, -0.2, 0.32, None),
        ({"green": 0.4, "red": 0.3}, -0.2, 0.32, {"green": 0.4, "red": 0.3}),
    ],
)
def test_the_preview_draws_proposed_limits_only_beside_values_on_their_scale(  # noqa: PLR0913, PLR0917 - a case
    session: Session, harness: Harness, body: dict[str, Any], stored: float | None, value: float, limits: object
) -> None:
    _open(session, harness)
    overlay = session.page.evaluate(OVERLAY, [body, [_ks("2026-01", stored)]])
    assert ([p["value"] for p in overlay["points"]], overlay["limits"]) == ([value], limits)


def test_the_panel_of_an_alert_says_the_scale_of_its_series(
    session: Session, harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    _serve(harness.model, [_ks("2026-01", -0.2)], monkeypatch)
    harness.model.add_alert("churn", "churn|3|ks|2026-01", severity="yellow", message="ks fell", metric="ks", column="")
    _open(session, harness, "model/churn/alerts")
    session.page.locator('tr[data-id="churn|3|ks|2026-01"]').click()
    expect(session.page.locator("[data-test=alert-panel] [data-test=scale-note]")).to_contain_text(f"are the {SCALE}")


# ---- the numbers -----------------------------------------------------------------------------------------------------

FIGURE = "async ([v, beside]) => (await import('/static/js/format.js')).figure(v, beside)"
EXACT = "async ([v, beside]) => (await import('/static/js/format.js')).exact(v, beside)"


@pytest.mark.parametrize(
    ("value", "beside", "text"),
    [
        (12345, [], "12,345"),
        ("12345", [], "12,345"),
        (1234567, [], "1,234,567"),
        (12345.678, [], "12,346"),
        (12345.678, [12346], "12,345.7"),
        (12350, [12345], "12,350"),
        (0.123456, [], "0.1235"),
        (0.250004, [0.25], "0.250004"),
        (0.25, [0.250004], "0.25"),
        (0.00001, [], "0.00001"),
        (0.00000001234, [], "1.234e-8"),
        (-0.00004, [], "-0.00004"),
        (0, [], "0"),
        ("0.0", [], "0"),
        (None, [0.1], "—"),
        ("", [], "—"),
        ("NaN", [], "—"),
        ("Infinity", [], "∞"),
    ],
)
def test_a_number_reads_as_it_was_measured(
    session: Session, harness: Harness, value: object, beside: list[float], text: str
) -> None:
    _open(session, harness)
    assert session.page.evaluate(FIGURE, [value, beside]) == text


def test_the_full_value_is_in_the_title_only_when_the_text_is_shorter(session: Session, harness: Harness) -> None:
    _open(session, harness)
    assert session.page.evaluate(EXACT, [0.123456, []]) == "0.123456"
    assert session.page.evaluate(EXACT, [12345, []]) is None


def test_a_value_and_the_limit_it_broke_never_read_the_same(
    session: Session, harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    broke = _point("2026-01", 12345.4, "red", metric="rows", green_limit=12000, red_limit=12345)
    _serve(harness.stability, [broke], monkeypatch)
    _open(session, harness)
    side = session.page.locator("[data-test=inspect]")
    session.page.locator("[data-test=column-node]").filter(has_text="amount").click()
    expect(side.locator(".reading .value")).to_have_text("12,345.4")
    expect(side.locator(".reading")).to_contain_text("red above 12,345")
    expect(side.locator(".ends")).to_contain_text("red limit 12,345")


def test_a_missing_value_has_no_bar_and_no_number_in_its_name(
    session: Session, harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    _serve(harness.stability, [_point("2025-12", 0.3, "red"), _point("2026-01", None, "no_data")], monkeypatch)
    _open(session, harness)
    figure = session.page.locator("[data-test=inspect] svg.figure")
    expect(figure).to_have_attribute("aria-label", "2025-12: 0.3, 2026-01: no data")
    expect(figure.locator("rect")).to_have_count(1)


def test_a_count_the_warehouse_wrote_as_text_is_not_a_red_zero(
    session: Session, harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = {"started_at": "2026-01-31T06:00:00+00:00", "status": "success", "gate": "passed", "message": ""}
    monkeypatch.setattr(
        harness.stability, "runs", lambda *_a, **_k: [{**run, "red": "0", "yellow": "3"}, {**run, "red": None}]
    )
    _open(session, harness, "stability/orders/runs")
    values = session.page.locator("[data-test=runs-table] .value")
    expect(values).to_have_text(["0", "3", "—", "—"])
    assert [v.get_attribute("class") for v in values.all()] == ["value green", "value yellow", "value ", "value "]


# ---- the time --------------------------------------------------------------------------------------------------------


@pytest.fixture
def in_sao_paulo(browser: Any, harness: Harness, tmp_path: Path) -> Iterator[Session]:  # noqa: ANN401
    """The page of a reader three hours behind UTC."""
    context = browser.new_context(
        timezone_id=SAO_PAULO, locale="en-US", extra_http_headers={"x-forwarded-email": "ana@example.com"}
    )
    yield Session(context, harness, tmp_path)
    context.close()


def test_a_change_made_late_in_the_evening_keeps_its_day_and_a_calendar_date_never_moves(
    in_sao_paulo: Session, harness: Harness
) -> None:
    row = dict.fromkeys(SETTINGS_COLUMNS, "")
    harness.settings.held.append({
        **row, "change_id": "c1", "monitor": "stability", "entity": "orders", "kind": "notify", "body": "true",
        "state": "applied", "direction": "tighten", "reason": "on call", "author": "ana@example.com",
        "effective_from": "2026-01-20", "created_at": "2026-01-20T01:30:00+00:00",  # 22:30 of the 19th there
    })  # fmt: skip
    _open(in_sao_paulo, harness, "stability/orders/settings")
    page = in_sao_paulo.page
    expect(page.locator("[data-test=settings-history] time")).to_have_text(re.compile(r"^1/19/2026, 10:30:00\sPM$"))
    expect(page.locator("[data-test=settings-effective] time")).to_have_text("1/20/2026")
    day = "async (v) => (await import('/static/js/format.js')).show('created_at', v)"
    assert page.evaluate(day, "2026-01-20") == "1/20/2026"  # a day with no time is not midnight in London


# ---- a read that failed ----------------------------------------------------------------------------------------------


def test_a_failed_alerts_read_shows_no_count_and_no_green(session: Session, harness: Harness) -> None:
    _refuse(session, "stability/alerts")
    _open(session, harness, "stability/orders/series")
    page = session.page
    incident = page.locator("[data-test=incident]")
    expect(incident.locator(".block-error")).to_have_text("Could not be read: the warehouse is stopped")
    expect(incident.locator("header .tag")).to_have_text("not read")
    expect(incident.locator("header .tag")).to_have_class("tag")
    expect(page.locator("#tab-alerts")).to_have_text("Alerts (not read)")
    cells = page.locator("[data-test=columns-table] tbody tr td:last-child")
    expect(cells).to_have_text(["not read", "not read"])


def test_a_failed_actions_read_never_says_that_nothing_was_decided(session: Session, harness: Harness) -> None:
    _refuse(session, "stability/actions")
    _open(session, harness, "stability/orders/alerts")
    session.page.locator("[data-test=alerts-table] tr.pick").first.click()
    expect(session.page.locator("[data-test=timeline]")).to_have_text(
        "The decisions could not be read: the warehouse is stopped"
    )


def test_a_failed_series_read_is_said_in_the_panel_the_preview_and_the_model_figures(
    session: Session, harness: Harness
) -> None:
    page = session.page
    _refuse(session, "(stability|model)/series")
    _open(session, harness, "stability/orders/alerts")
    page.locator("[data-test=alerts-table] tr.pick").first.click()
    expect(page.locator("[data-test=panel-chart]")).to_have_text(
        "The series could not be read: the warehouse is stopped"
    )
    _open(session, harness, "model")
    page.wait_for_selector("[data-test=status-card]")
    figures = page.locator("[data-test=figures] .kpi")
    expect(figures.filter(has_text="Metrics judged").locator(".kpi-value")).to_have_text("not read")
    expect(figures.filter(has_text="Metrics without a rule").locator(".kpi-value")).to_have_text("not read")


def _head(session: Session) -> dict[str, str]:
    """The facts of a detail's head, by name."""
    read = "(all) => Object.fromEntries(all.map((f) => [f.children[0].textContent, f.children[1].textContent]))"
    return session.page.locator(".detail-head .facts > div").evaluate_all(read)


@pytest.mark.parametrize("path", ["stability/orders/series", "model/churn/series"])
def test_the_head_of_a_detail_never_keeps_the_light_and_the_gate_of_a_failed_refresh(
    session: Session, harness: Harness, path: str
) -> None:
    harness.stability.judge(0, status="green")
    harness.model.judge(0, light="green")
    harness.model.judge(1, light="green")
    _open(session, harness, path)
    head = session.page.locator(".detail-head")
    expect(head.locator(".green")).to_have_count(1)
    expect(head).to_contain_text("Gate: passed")
    _refuse(session, "(overview|(stability|model)/runs)")
    _refresh(session)
    expect(head).to_contain_text("State: not read")
    expect(head).to_contain_text("Gate: not read")
    expect(head.locator(".green")).to_have_count(0)
    expect(head.locator("[data-test=stale]")).to_have_count(1)
    assert _head(session)["Period"] == "2026-01"  # under the note that says it is from an earlier read


def test_a_failed_refresh_of_the_runs_leaves_no_last_run_of_an_earlier_read(session: Session, harness: Harness) -> None:
    _open(session, harness, "model/churn/series")
    expect(session.page.locator(".detail-head .facts")).to_contain_text(re.compile("Period.*Last run.*ago"))
    assert "ago" in _head(session)["Last run"]
    _refuse(session, "model/runs")
    _refresh(session)
    expect(session.page.locator(".detail-head .facts")).to_contain_text("not read")
    assert _head(session)["Last run"] == "not read"


@pytest.mark.parametrize(
    ("path", "facts"),
    [
        ("stability/orders/series", ["Period", "Binning", "Owner", "Task", "Last run"]),
        ("model/churn/series", ["Period", "Versions", "Task", "Last run"]),
    ],
)
def test_the_head_says_which_facts_a_failed_first_read_did_not_bring(
    session: Session, harness: Harness, path: str, facts: list[str]
) -> None:
    _refuse(session, "(overview|(stability|model)/runs)")
    _open(session, harness, path)
    head = session.page.locator(".detail-head")
    expect(head.locator(".block-error")).to_have_text("Could not be read: the warehouse is stopped")
    expect(head).to_contain_text("State: not read")
    expect(head).to_contain_text("Gate: not read")
    assert _head(session) == dict.fromkeys(facts, "not read")


STALE = [  # path, the read that fails, where its figure is and what stands there
    ("", "stability/alerts", "[data-test=inspect]", "Open alerts · not read"),
    ("", "overview", "[data-test=figures]", "Datasets monitored"),
    ("stability/orders/series", "stability/alerts", "[data-test=incident] header .tag", "not read"),
    ("stability/orders/series", "overview", ".detail-head .tags", "State: not read"),
    ("model/churn/series", "overview", ".detail-head .tags", "State: not read"),
    ("stability/orders/marks", "stability/marks", "#tab-marks", "Marks (not read)"),
    ("stability/orders/runs", "stability/runs", "[data-test=runs-table]", "Success"),
    ("stability/orders/settings", "settings", "[data-test=settings-pending]", "The proposals could not be read."),
    ("model", "model/alerts", "[data-test=model-alerts] h2", "Open alerts · not read"),
]


@pytest.mark.parametrize("case", STALE)
def test_a_failed_refresh_says_that_what_is_shown_is_older(
    session: Session, harness: Harness, case: tuple[str, str, str, str]
) -> None:
    path, refused, place, text = case
    _open(session, harness, path)
    session.page.wait_for_selector("[data-test=status-card], [data-test=detail]")
    expect(session.page.locator(".skeleton")).to_have_count(0)
    _refuse(session, refused)
    _refresh(session)
    expect(session.page.locator("[data-test=stale]").first).to_have_text(
        "Could not be read again: the warehouse is stopped. This is from an earlier read."
    )
    expect(session.page.locator(place)).to_contain_text(text)
    for good in ("None.", "No open alert", "No mark in force", "No decision yet", "No proposal waits", "No change yet"):
        expect(session.page.get_by_text(good)).to_have_count(0)


def test_the_preview_of_operations_with_no_series_read_says_so_and_counts_nothing(
    session: Session, harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    page = session.page
    monkeypatch.setattr(harness.stability, "read_series", None)
    _open(session, harness, "stability/orders/settings")
    form = page.locator("[data-test=settings-form]")
    form.locator("[name=key]").fill("amount-psi")
    for name, value in {"metric": "psi", "column": "amount", "green": "0.1", "red": "0.15"}.items():
        form.locator(f"[data-field={name}]").fill(value)
    form.locator("[name=reason]").fill("review")
    form.locator("[value=preview]").click()
    preview = page.locator("[data-test=settings-preview]")
    expect(preview.locator("[data-test=preview-note]")).to_contain_text("The stored series could not be read")
    expect(preview).not_to_contain_text("Colours changed")
    expect(preview).not_to_contain_text("Alerts opened")


def test_the_preview_counts_every_change_and_says_where_its_series_starts(
    session: Session, harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    page = session.page
    points = [_point(f"2026-{n:03d}", 0.2, "yellow", status="yellow") for n in range(60)]
    _serve(harness.stability, points, monkeypatch)
    harness.stability.cut = ("2026-000", False)
    _refuse(session, "stability/series")
    _open(session, harness, "stability/orders/settings")
    form = page.locator("[data-test=settings-form]")
    rule = {"metric": "psi", "column": "amount", "green": "0.1", "red": "0.15"}
    form.locator("[name=key]").fill("amount-psi")
    for name, value in rule.items():
        form.locator(f"[data-field={name}]").fill(value)
    form.locator("[name=reason]").fill("review")
    form.locator("[value=preview]").click()
    preview = page.locator("[data-test=settings-preview]")
    expect(preview).to_contain_text("Colours changed (60) the first 50 are listed")
    expect(preview.locator("[data-test=preview-changes] tbody tr")).to_have_count(50)
    expect(preview.locator("[data-test=series-cut]")).to_contain_text("The series starts in 2026-000")
    expect(preview.locator("[data-test=preview-series]")).to_contain_text("The series could not be read")
