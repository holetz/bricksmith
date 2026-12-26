"""Alert triage in a real browser, offline: filter, sort, group, select, keyboard, side panel, optimistic decisions."""
# ruff: noqa: PT018 - dense assertions over a page's visible state

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

import pytest
from playwright.sync_api import expect

from tests.unit.app.browser.harness import wait_for

if TYPE_CHECKING:
    from tests.fixtures.app_browser import Session
    from tests.unit.app.browser.harness import Harness

PSI = "orders|amount|psi|2026-01"
MEAN = "orders|amount|mean|2025-12"
AGE_PSI = "orders|age|psi|2026-01"
AGE_MEAN = "orders|age|mean|2025-12"
JSON = "application/json"


def _queue(harness: Harness) -> None:
    """Add two alerts to the two the fake opens: four, over two columns, two metrics and two segments."""
    harness.stability.add_alert(
        "orders", AGE_PSI, severity="red", column="age", metric="psi", segment="eu", message="age drifted in eu"
    )
    harness.stability.add_alert(
        "orders", AGE_MEAN, severity="yellow", column="age", metric="mean", segment="us", message="age mean moved"
    )


def _open(session: Session, harness: Harness) -> None:
    session.open(harness.url + "/#/stability/orders/alerts")
    expect(session.page.locator("[data-test=alerts]")).to_be_visible()
    session.page.wait_for_selector("[data-test=alerts-table]")
    # The policy bounds the action bar: wait for it by its marker, so a failed read fails here, not on an attribute.
    expect(session.page.locator("[data-test=action-bar]")).to_have_attribute("data-policy", "ready")


def _pump(session: Session) -> bool:
    """Let the requests of the page reach this side: ``wait_for`` alone only sleeps."""
    session.page.evaluate("1")
    return True


def _rows(session: Session) -> Any:  # noqa: ANN401
    return session.page.locator("[data-test=alerts-table] tbody tr.pick")


def _ids(session: Session) -> list[str]:
    return [r.get_attribute("data-id") or "" for r in _rows(session).all()]


def _choose(session: Session, name: str, value: str) -> None:
    session.page.locator(f"[data-test=filter-{name}]").select_option(value)


def _box(session: Session, alert_id: str) -> Any:  # noqa: ANN401
    return session.page.locator(f'[data-test=alerts-table] tr[data-id="{alert_id}"] input[type=checkbox]')


def _none_selected(session: Session) -> None:
    """Nothing is ticked (the cursor may still sit on an alert, which then reads as focused)."""
    expect(session.page.locator("[data-test=selection]")).to_have_text(re.compile(r"^(No alert selected|Focused: .*)$"))


def _save(session: Session, reason: str = "because") -> None:
    bar = session.page.locator("[data-test=action-bar]")
    bar.locator("[name=reason]").fill(reason)
    bar.get_by_role("button", name="Save decision").click()


# --- 4.1: sort, filter, search, group ------------------------------------------------------------------------------


def test_filters_narrow_the_queue_by_severity_column_metric_and_segment(session: Session, harness: Harness) -> None:
    _queue(harness)
    _open(session, harness)
    expect(_rows(session)).to_have_count(4)
    _choose(session, "severity", "red")
    assert _ids(session) == [PSI, AGE_PSI]
    _choose(session, "column", "age")
    assert _ids(session) == [AGE_PSI]
    _choose(session, "column", "")
    _choose(session, "severity", "")
    _choose(session, "metric", "mean")
    assert _ids(session) == [MEAN, AGE_MEAN]
    _choose(session, "segment", "us")
    assert _ids(session) == [AGE_MEAN]
    expect(session.page.locator("[data-test=queue-count]")).to_have_text("1 of 4 alerts")
    _choose(session, "metric", "psi")
    expect(session.page.locator("[data-test=alerts-table]")).to_have_text("No alert matches the filters.")
    session.page.get_by_role("button", name="Reset").click()
    expect(_rows(session)).to_have_count(4)


def test_the_pending_filter_separates_decided_alerts_from_the_rest(session: Session, harness: Harness) -> None:
    _queue(harness)
    harness.stability.decide("orders", alert_id=PSI, action="analysis", reason="looking", author="bo@example.org")
    _open(session, harness)
    _choose(session, "pending", "yes")
    assert _ids(session) == [PSI]
    _choose(session, "pending", "no")
    assert _ids(session) == [MEAN, AGE_PSI, AGE_MEAN]


def test_search_matches_the_message_without_regard_to_case(session: Session, harness: Harness) -> None:
    _queue(harness)
    _open(session, harness)
    session.page.locator("[data-test=search]").fill("MEAN")
    assert _ids(session) == [MEAN, AGE_MEAN]
    session.page.locator("[data-test=search]").fill("drifted")
    assert _ids(session) == [PSI, AGE_PSI]


def test_sort_by_a_column_flips_on_the_second_click_and_marks_the_header(session: Session, harness: Harness) -> None:
    _queue(harness)
    _open(session, harness)
    header = session.page.locator("[data-test=alerts-table] th").filter(
        has=session.page.get_by_role("button", name="Alert")
    )
    header.get_by_role("button").click()
    assert _ids(session) == sorted([PSI, MEAN, AGE_PSI, AGE_MEAN])
    expect(header).to_have_attribute("aria-sort", "ascending")
    header.get_by_role("button").click()
    assert _ids(session) == sorted([PSI, MEAN, AGE_PSI, AGE_MEAN], reverse=True)
    expect(header).to_have_attribute("aria-sort", "descending")
    session.page.get_by_role("button", name="Severity").click()
    assert set(_ids(session)[:2]) == {PSI, AGE_PSI}  # red before yellow


def test_group_by_column_shows_counts_and_collapses(session: Session, harness: Harness) -> None:
    _queue(harness)
    _open(session, harness)
    session.page.locator("[data-test=group-by]").select_option("column")
    groups = session.page.locator("[data-test=group-row]")
    expect(groups).to_have_count(2)
    expect(groups.nth(0)).to_contain_text("age")
    expect(groups.nth(0)).to_contain_text("2 alerts")
    expect(groups.nth(1)).to_contain_text("amount")
    assert _ids(session) == [AGE_PSI, AGE_MEAN, PSI, MEAN]
    toggle = groups.nth(0).get_by_role("button")
    toggle.click()
    expect(toggle).to_have_attribute("aria-expanded", "false")
    assert _ids(session) == [PSI, MEAN]
    session.page.locator("[data-test=group-by]").select_option("metric")
    expect(groups).to_have_count(2)
    session.page.locator("[data-test=group-by]").select_option("")
    expect(groups).to_have_count(0)
    expect(_rows(session)).to_have_count(4)


# --- 4.2: selection and the action bar -----------------------------------------------------------------------------


def test_shift_click_selects_the_range_in_the_order_on_screen(session: Session, harness: Harness) -> None:
    _queue(harness)
    _open(session, harness)
    selection = session.page.locator("[data-test=selection]")
    _box(session, PSI).click()
    _box(session, AGE_PSI).click(modifiers=["Shift"])
    expect(selection).to_have_text("3 selected")
    assert [_box(session, i).is_checked() for i in (PSI, MEAN, AGE_PSI, AGE_MEAN)] == [True, True, True, False]
    session.page.get_by_role("button", name="Clear selection").click()
    expect(selection).to_have_text(f"Focused: {AGE_PSI}")  # the cursor stays where the click left it
    session.page.locator("[data-test=group-by]").select_option("metric")  # on screen: mean (2), then psi (2)
    _box(session, MEAN).click()
    session.page.locator(f'tr[data-id="{AGE_PSI}"]').click(modifiers=["Shift"])  # a row, not its box
    expect(selection).to_have_text("4 selected")


def test_select_all_matching_selects_exactly_the_filtered_rows(session: Session, harness: Harness) -> None:
    _queue(harness)
    _open(session, harness)
    _choose(session, "column", "age")
    session.page.locator("[data-test=select-all]").click()
    expect(session.page.locator("[data-test=selection]")).to_have_text("2 selected")
    _choose(session, "column", "")
    assert [_box(session, i).is_checked() for i in (PSI, MEAN, AGE_PSI, AGE_MEAN)] == [False, False, True, True]


def test_the_action_bar_bounds_the_end_date_by_the_policy(session: Session, harness: Harness) -> None:
    _open(session, harness)
    bar = session.page.locator("[data-test=action-bar]")
    until = bar.locator("[name=valid_until]")
    expect(until).to_have_attribute("min", "2026-02-01")
    expect(until).to_have_attribute("max", "2026-05-02")  # the ignore maximum, 90 days
    expect(until).to_have_value("2026-02-08")
    bar.locator("[name=action][value=snooze]").check()
    expect(until).to_have_attribute("max", "2026-02-04")  # the snooze maximum, 3 days
    expect(until).to_have_value("2026-02-02")
    bar.locator("[name=action][value=closed]").check()
    expect(until).to_be_disabled()
    expect(bar.locator("[name=resolution]")).to_be_visible()
    assert bar.locator("[name=reason]").get_attribute("required") is not None


def test_a_failed_first_policy_read_is_retried_and_the_bar_recovers(session: Session, harness: Harness) -> None:
    calls: list[str] = []

    def flaky(route: Any) -> None:  # noqa: ANN401
        calls.append(route.request.url)
        if len(calls) == 1:
            route.fulfill(status=500, content_type=JSON, body='{"error": "policy unavailable"}')
        else:
            route.continue_()

    session.page.route("**/api/policy", flaky)
    _open(session, harness)
    assert len(calls) >= 2
    until = session.page.locator("[data-test=action-bar] [name=valid_until]")
    expect(until).to_have_attribute("min", "2026-02-01")
    expect(session.page.locator("[data-test=policy-error]")).to_have_count(0)


def test_a_policy_that_stays_unreadable_is_shown_in_the_action_bar(session: Session, harness: Harness) -> None:
    session.page.route(
        "**/api/policy", lambda route: route.fulfill(status=500, content_type=JSON, body='{"error": "no policy"}')
    )
    session.open(harness.url + "/#/stability/orders/alerts")
    bar = session.page.locator("[data-test=action-bar]")
    expect(bar).to_have_attribute("data-policy", "error")
    expect(session.page.locator("[data-test=policy-error]")).to_contain_text("no policy")


def test_a_selection_over_the_server_limit_goes_in_confirmed_batches(session: Session, harness: Harness) -> None:
    harness.stability.seed("orders", 248)  # 250 with the two the fake opens
    _open(session, harness)
    session.page.locator("[data-test=select-all]").click()
    expect(session.page.locator("[data-test=selection]")).to_have_text("250 selected")
    _save(session, "batch")
    confirm = session.page.locator("[data-test=batch-confirm]")
    expect(confirm).to_contain_text("batch 1 of 2: 200 alerts")
    assert session.sent("/api/stability/actions") == []  # nothing is sent before the confirmation
    session.page.locator("[data-test=batch-yes]").click()
    expect(confirm).to_contain_text("batch 2 of 2: 50 alerts")
    session.page.locator("[data-test=batch-yes]").click()
    expect(confirm).to_have_count(0)
    first, second = session.sent("/api/stability/actions")
    assert (len(first["targets"]), len(second["targets"])) == (200, 50)
    assert first["decision"] == second["decision"] and first["decision"]["action"] == "ignore"
    assert len({t["alert_id"] for t in first["targets"] + second["targets"]}) == 250
    assert wait_for(lambda: len(harness.stability.decisions) == 250)
    _none_selected(session)


# --- 4.3: keyboard --------------------------------------------------------------------------------------------------


def test_keyboard_moves_selects_and_decides_on_the_selection(session: Session, harness: Harness) -> None:
    _queue(harness)
    _open(session, harness)
    page = session.page
    page.keyboard.press("j")
    expect(page.locator("tr.cursor")).to_have_attribute("data-id", PSI)
    page.keyboard.press("j")
    page.keyboard.press("j")
    page.keyboard.press("k")
    expect(page.locator("tr.cursor")).to_have_attribute("data-id", MEAN)
    page.keyboard.press("x")
    expect(page.locator("[data-test=selection]")).to_have_text("1 selected")
    page.keyboard.press("x")
    _none_selected(session)
    page.keyboard.press("x")
    page.keyboard.press("j")
    page.keyboard.press("x")
    expect(page.locator("[data-test=selection]")).to_have_text("2 selected")
    page.keyboard.press("s")
    bar = page.locator("[data-test=action-bar]")
    expect(bar.locator("[name=action]:checked")).to_have_value("snooze")
    expect(bar.locator("[name=reason]")).to_be_focused()
    page.keyboard.type("keyboard")
    expect(bar.locator("[name=reason]")).to_have_value("keyboard")
    # the pending badge lasts only until the answer arrives: hold the answer so the assertion cannot miss it
    page.route("**/api/stability/actions", lambda route: (page.wait_for_timeout(800), route.continue_()))
    # the end date follows the action one render later; an Enter before it submits an out-of-range date, which the
    # browser refuses without a request
    expect(bar.locator("[name=valid_until]")).to_have_value("2026-02-02")
    page.keyboard.press("Enter")
    expect(page.locator("[data-test=alerts-table] .badge[data-status=pending]")).to_have_count(2)
    assert wait_for(lambda: _pump(session) and bool(session.sent("/api/stability/actions")))  # the badge comes first
    [sent] = session.sent("/api/stability/actions")
    assert sent["decision"] == {"action": "snooze", "valid_until": "2026-02-02", "reason": "keyboard"}
    assert [t["alert_id"] for t in sent["targets"]] == [MEAN, AGE_PSI]
    assert all(t["name"] == "orders" and t["seen"] == "" for t in sent["targets"])
    page.unroute_all(behavior="wait")  # let the held answer finish before the page closes


def test_keyboard_decides_on_the_focused_alert_with_the_single_body(session: Session, harness: Harness) -> None:
    _open(session, harness)
    page = session.page
    page.keyboard.press("j")
    page.keyboard.press("j")
    page.keyboard.press("a")
    expect(page.locator("[data-test=action-bar] [name=action]:checked")).to_have_value("analysis")
    page.keyboard.type("look closer")
    page.keyboard.press("Enter")
    expect(page.locator("[data-test=alerts-table] .badge[data-status=pending]")).to_have_count(1)
    assert session.sent("/api/stability/action") == [
        {"action": "analysis", "reason": "look closer", "alert_id": MEAN, "name": "orders", "seen": ""},
    ]  # fmt: skip


def test_shortcuts_are_off_while_typing_and_the_help_lists_them(session: Session, harness: Harness) -> None:
    _open(session, harness)
    page = session.page
    page.keyboard.press("/")
    expect(page.locator("[data-test=search]")).to_be_focused()
    page.keyboard.type("jxs?")
    expect(page.locator("[data-test=search]")).to_have_value("jxs?")
    _none_selected(session)
    expect(page.locator("[data-test=help]")).to_have_count(0)
    page.locator("[data-test=search]").fill("")
    page.locator("body").click(position={"x": 5, "y": 400})
    page.keyboard.press("?")
    help_ = page.locator("[data-test=help]")
    expect(help_).to_be_visible()
    expect(help_).to_have_attribute("role", "dialog")
    for key in ("j / k", "x", "i", "s", "c", "a", "/", "?"):
        expect(help_.locator("kbd", has_text=key).first).to_be_visible()
    page.keyboard.press("Escape")
    expect(help_).to_have_count(0)
    page.keyboard.press("?")
    expect(help_).to_be_visible()
    page.keyboard.press("?")
    expect(help_).to_have_count(0)
    page.keyboard.press("c")
    expect(page.locator("[data-test=action-bar] [name=action]:checked")).to_have_value("closed")


# --- 4.4: the side panel --------------------------------------------------------------------------------------------


def test_the_panel_shows_the_message_the_decision_timeline_and_the_focused_chart(
    session: Session, harness: Harness
) -> None:
    harness.stability.decide(
        "orders", alert_id=PSI, action="analysis", reason="looking into it", author="bo@example.org"
    )
    _open(session, harness)
    page = session.page
    expect(page.locator("[data-test=alert-panel]")).to_have_count(0)
    page.locator(f'tr[data-id="{PSI}"]').click()
    panel = page.locator("[data-test=alert-panel]")
    expect(panel).to_be_visible()
    expect(panel.locator("[data-test=panel-id]")).to_have_text(PSI)
    expect(panel.locator("[data-test=panel-message]")).to_have_text("amount drifted: psi 0.31 over the limit 0.25")
    entry = panel.locator("[data-test=timeline] li")
    expect(entry).to_have_count(1)
    expect(entry).to_contain_text("Analysis")
    expect(entry).to_contain_text("bo@example.org")
    expect(entry).to_contain_text("looking into it")
    expect(panel.locator("[data-test=panel-chart] canvas")).to_be_visible()
    session.shot("alert-panel")
    page.keyboard.press("j")  # the panel follows the cursor: the second alert has no series and no decision
    expect(panel.locator("[data-test=panel-id]")).to_have_text(MEAN)
    expect(panel.locator("[data-test=timeline]")).to_have_text("No decision yet.")
    expect(panel.locator("[data-test=panel-chart]")).to_have_text("No series matches this alert.")
    page.keyboard.press("Escape")
    expect(panel).to_have_count(0)
    page.locator(f'tr[data-id="{PSI}"]').click()
    panel.get_by_role("button", name="Close the alert panel").click()
    expect(panel).to_have_count(0)
    assert session.console == []


# --- 4.5: optimistic decisions --------------------------------------------------------------------------------------


def _hold(session: Session, path: str) -> list[Any]:
    """Hold the requests of ``path``; one leaves after the page shows the guess: wait with :func:`_pump`."""
    held: list[Any] = []
    session.page.route(f"**{path}", lambda route: held.append(route))  # noqa: PLW0108 - a builtin has no impl hook
    return held


def test_optimistic_a_decision_is_pending_before_the_response(session: Session, harness: Harness) -> None:
    _open(session, harness)
    held = _hold(session, "/api/stability/actions")
    _box(session, PSI).check()
    _save(session)
    pending = session.page.locator("[data-test=alerts-table] .badge[data-status=pending]")
    expect(pending).to_have_count(1)  # before the server answered
    assert wait_for(lambda: _pump(session) and len(held) == 1) and harness.stability.decisions == []
    held[0].continue_()
    assert wait_for(lambda: len(harness.stability.decisions) == 1)
    expect(pending).to_have_count(1)  # now the server's own pending
    _none_selected(session)


def test_conflict_the_newer_row_replaces_the_guess_with_a_notice(session: Session, harness: Harness) -> None:
    _open(session, harness)
    expect(_rows(session)).to_have_count(2)
    harness.stability.decide("orders", alert_id=PSI, action="analysis", reason="by someone", author="bo@example.org")
    _box(session, PSI).check()
    _save(session)
    notice = session.page.locator("[data-test=notice]")
    expect(notice).to_contain_text("newer decision")
    expect(notice).to_contain_text("Analysis by bo@example.org")
    expect(session.page.locator("[data-test=alerts-table] .badge[data-status=pending]")).to_have_count(1)  # theirs
    assert len(harness.stability.decisions) == 1  # ours was refused, nothing written over theirs
    assert len(session.sent("/api/stability/actions")) == 1


def test_rollback_a_server_error_returns_the_row_with_the_message(session: Session, harness: Harness) -> None:
    _open(session, harness)
    session.page.route(
        "**/api/stability/actions",
        lambda route: route.fulfill(status=500, content_type=JSON, body='{"error": "warehouse unavailable"}'),
    )
    _box(session, PSI).check()
    _save(session, "will not stick")
    notice = session.page.locator("[data-test=notice]")
    expect(notice).to_contain_text("warehouse unavailable")
    expect(session.page.locator("[data-test=alerts-table] .badge[data-status=pending]")).to_have_count(0)
    expect(session.page.locator("[data-test=selection]")).to_have_text("1 selected")  # nothing was lost
    expect(session.page.locator("[data-test=action-bar] [name=reason]")).to_have_value("will not stick")
    assert harness.stability.decisions == []


def test_a_single_alert_decision_rolls_back_and_conflicts_like_a_bulk_one(session: Session, harness: Harness) -> None:
    _open(session, harness)
    session.page.route(
        "**/api/stability/action",
        lambda route: route.fulfill(status=500, content_type=JSON, body='{"error": "lakebase is down"}'),
    )
    session.page.keyboard.press("j")
    _save(session)
    expect(session.page.locator("[data-test=notice]")).to_contain_text("lakebase is down")
    expect(session.page.locator("[data-test=alerts-table] .badge[data-status=pending]")).to_have_count(0)


def _read_again(session: Session, harness: Harness, before: int, names: set[str]) -> None:
    """Wait for the reads ``names`` after ``before``; when they never come, fail with the evidence of the moment.

    A miss has three possible causes (the budget under load, a write that never went out, a read the page never
    issued) and the evidence tells them apart: what was read after ``before``, what the page posted, which requests
    failed or were refused, and what the page and the fake stability store say.
    """
    if wait_for(lambda: names <= set(harness.probe.reads[before:])):
        return
    selection = session.page.locator("[data-test=selection]").inner_text()
    notice = session.page.locator("[data-test=notice]")
    shown = notice.inner_text() if notice.count() else ""
    pytest.fail(
        f"no {sorted(names - set(harness.probe.reads[before:]))} read after the decision: "
        f"reads after: {harness.probe.reads[before:]}; posted: {[url for url, _ in session.posts]}; "
        f"failed: {session.failed}; refused: {session.refused}; console: {session.console}; "
        f"selection: {selection!r}; notice: {shown!r}; decisions recorded: {len(harness.stability.decisions)}",
        pytrace=False,
    )


def test_refresh_after_a_decision_reads_only_the_alerts_actions_and_status(session: Session, harness: Harness) -> None:
    _open(session, harness)
    expect(session.page.locator("[data-test=chart], [data-test=alerts-table]").first).to_be_visible()
    assert wait_for(lambda: {"series", "marks", "alerts", "actions"} <= set(harness.probe.reads))
    before = len(harness.probe.reads)
    _box(session, PSI).check()
    _save(session)
    _read_again(session, harness, before, {"alerts", "actions", "status"})
    expect(session.page.locator("[data-test=alerts-table] .badge[data-status=pending]")).to_have_count(1)
    assert not {"series", "marks"} & set(harness.probe.reads[before:])


def _reads_exceed(session: Session, reads: list[str], count: int) -> bool:
    """Pump the page's events until more than ``count`` policy answers arrived, then let the page render them."""
    for _ in range(100):
        if len(reads) > count:
            session.page.evaluate("new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done)))")
            session.page.wait_for_timeout(100)
            return True
        session.page.wait_for_timeout(50)
    return False


def _until(session: Session) -> Any:  # noqa: ANN401
    return session.page.locator("[data-test=action-bar] [name=valid_until]")


def _lost(session: Session, reads: list[str]) -> str:
    """What the page's requests say when an expected read never came: a cut connection, a refusal or no request."""
    return f"answers: {len(reads)}; failed: {session.failed}; refused: {session.refused}; console: {session.console}"


def test_a_typed_end_date_survives_a_refresh_tick_and_a_visibility_change(session: Session, harness: Harness) -> None:
    reads: list[str] = []
    session.page.on(
        "response", lambda response: reads.append(response.url) if response.url.endswith("/api/policy") else None
    )
    _open(session, harness)
    _until(session).fill("2026-03-15")
    before = len(reads)
    session.page.get_by_role("button", name="Refresh").click()
    # the policy was read again, and handed over as a new object
    assert _reads_exceed(session, reads, before), _lost(session, reads)
    session.page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    assert _reads_exceed(session, reads, before + 1), _lost(session, reads)
    expect(_until(session)).to_have_value("2026-03-15")
    session.page.locator("[data-test=action-bar] [name=action][value=snooze]").check()  # an action change resets it
    expect(_until(session)).to_have_value("2026-02-02")


def test_a_typed_end_date_outside_the_new_bounds_is_reset(session: Session, harness: Harness) -> None:
    state = {"shift": False}

    def moving(route: Any) -> None:  # noqa: ANN401
        response = route.fetch()
        payload = response.json()
        if state["shift"]:
            payload["policy"]["today"] = "2026-03-20"  # the typed date now lies before the minimum
        route.fulfill(response=response, json=payload)

    session.page.route("**/api/policy", moving)
    _open(session, harness)
    _until(session).fill("2026-03-15")
    state["shift"] = True
    session.page.get_by_role("button", name="Refresh").click()
    expect(_until(session)).to_have_attribute("min", "2026-03-20")
    expect(_until(session)).not_to_have_value("2026-03-15")


def test_a_refresh_cut_by_the_network_is_read_again_and_not_lost(session: Session, harness: Harness) -> None:
    answers: list[str] = []
    session.page.on(
        "response", lambda response: answers.append(response.url) if response.url.endswith("/api/policy") else None
    )
    _open(session, harness)
    before, cut = len(answers), []

    def cut_once(route: Any) -> None:  # noqa: ANN401
        if cut:
            route.continue_()
        else:
            cut.append(route.request.url)
            route.abort("connectionreset")

    session.page.route("**/api/policy", cut_once)
    session.page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    assert _reads_exceed(session, answers, before), _lost(session, answers)
    assert len(cut) == 1 and [url for url, _ in session.failed] == cut


def test_a_decision_cut_by_the_network_is_reported_and_never_sent_twice(session: Session, harness: Harness) -> None:
    _open(session, harness)
    session.page.route("**/api/stability/actions", lambda route: route.abort("connectionreset"))
    _box(session, PSI).check()
    _save(session)
    expect(session.page.locator("[data-test=notice]")).not_to_have_text("")
    session.page.wait_for_timeout(600)  # longer than the pause before a read is repeated
    assert len(session.sent("/api/stability/actions")) == 1
    assert harness.stability.decisions == []
