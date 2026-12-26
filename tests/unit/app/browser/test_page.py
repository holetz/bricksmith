"""The monitoring page in a real browser, offline: navigation, parallel loading, themes and every write path."""
# ruff: noqa: PT018 - dense assertions over a page's visible state

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest
from playwright.sync_api import expect

from tests.unit.app.browser.harness import wait_for

if TYPE_CHECKING:
    from playwright.sync_api import Page, Route

    from tests.fixtures.app_browser import Session
    from tests.unit.app.browser.harness import Harness

RULE = json.dumps({"id": "amount-psi", "metric": "psi", "column": "amount", "limits": {"green": 0.1, "red": 0.2}})


def _open(session: Session, harness: Harness, hash_: str = "") -> None:
    session.open(harness.url + hash_)
    session.page.wait_for_selector("[data-test=status-card], [data-test=detail]")


def _pump(page: Page) -> bool:
    """Let the page's events reach the test's callbacks."""
    page.evaluate("1")
    return True


def _detail(session: Session, harness: Harness, tab: str, entity: str = "stability/orders") -> None:
    _open(session, harness, f"/#/{entity}/{tab}")
    expect(session.page.locator(f"[data-test=panel-{tab}]")).to_be_visible()


def test_the_stability_overview_goes_from_the_figures_to_the_catalog_and_the_list(
    session: Session, harness: Harness
) -> None:
    page = session.page
    _open(session, harness)
    figures = page.locator("[data-test=figures] .kpi")
    expect(page.locator("[data-test=periods-behind] .kpi-value")).to_have_text("2")
    assert [f.inner_text().split() for f in figures.all()][:4] == [
        ["Datasets", "monitored", "2"], ["Critical", "1"], ["Attention", "0"],
        ["Periods", "behind", "schedule", "2", "in", "1", "dataset"],
    ]  # fmt: skip
    cards = page.locator("[data-test=status-card]")
    expect(cards).to_have_count(2)
    orders = cards.filter(has_text="orders")
    expect(orders).to_have_attribute("data-status", "red")
    expect(orders).to_contain_text("2 alerts")
    expect(orders.locator(".dot")).to_have_text("Critical")  # the word behind the colour
    expect(cards.filter(has_text="customers")).to_contain_text("Up to date")
    side = page.locator("[data-test=inspect]")
    expect(side).to_contain_text("orders")  # the worst dataset is the one picked
    expect(side).to_contain_text("amount drifted")
    page.locator("[data-test=column-node]").filter(has_text="amount").click()
    expect(side).to_contain_text("orders.amount")
    expect(side.locator(".value.red")).to_have_text("0.31")
    session.shot("overview-light")
    page.locator("[data-test=overview-list]").click()
    expect(page.locator("[data-test=entities] tbody tr")).to_have_count(2)
    headers = page.locator("[data-test=entities] th").all_inner_texts()
    assert "Open alerts" in headers and "Last run" in headers and not any("_" in h for h in headers)
    page.locator("[data-test=state-filter] [data-value=red]").click()
    expect(page.locator("[data-test=entities] tbody tr")).to_have_count(1)
    session.shot("overview-list")
    page.locator("[data-test=entities] tbody tr").click()
    expect(page.locator("[data-test=detail-title]")).to_have_text("orders")
    assert session.console == []


def test_a_button_of_the_side_card_keeps_the_focus_while_the_blocks_above_it_load(
    session: Session, harness: Harness
) -> None:
    page = session.page
    held: list[Route] = []
    page.route("**/api/stability/series*", held.append)
    _open(session, harness)
    button = page.locator("[data-test=open-detail]")
    button.focus()
    expect(button).to_be_focused()
    first = button.element_handle()
    wait_for(lambda: _pump(page) and bool(held))
    held[0].continue_()
    expect(page.locator("[data-test=inspect] .reading").first).to_be_visible()
    assert first.evaluate("(e) => e.isConnected"), "the page built the button again when the series arrived"
    expect(button).to_be_focused()


def test_the_catalog_nests_a_name_by_its_parts_and_a_group_takes_the_worst_light(
    session: Session, harness: Harness
) -> None:
    page = session.page
    rows = [{**r, "dataset": f"main.{r['domain']}.{r['dataset']}"} for r in harness.stability.status()]
    harness.stability.status = lambda: rows  # type: ignore[method-assign]
    _open(session, harness)
    tree = page.locator("[data-test=catalog]")
    expect(tree.get_by_title("main", exact=True)).to_have_attribute("data-status", "red")
    expect(tree.get_by_title("main", exact=True)).to_contain_text("1 crit. · 2 tables")
    expect(tree.get_by_title("main.people", exact=True)).to_have_attribute("data-status", "green")
    expect(page.locator("[data-test=status-card]")).to_have_count(1)  # only where there is a problem
    tree.get_by_title("main.people", exact=True).click()
    expect(page.locator("[data-test=status-card]")).to_have_count(2)
    triage = page.locator("[data-test=triage-worst]")
    expect(triage).to_have_text("Triage 2 alerts in orders")  # of one dataset, not of the whole overview
    expect(triage).to_have_accessible_name("Triage 2 alerts in main.sales.orders")
    expect(triage).to_have_attribute("href", "#/stability/main.sales.orders/alerts")
    page.get_by_role("button", name="Collapse all").click()
    expect(page.locator("[data-test=status-card]")).to_have_count(0)


def test_the_model_overview_lists_the_metrics_and_alerts_of_the_chosen_version(
    session: Session, harness: Harness
) -> None:
    page = session.page
    _open(session, harness, "/#/model")
    chips = page.locator("[data-test=status-card]")
    expect(chips).to_have_count(2)
    expect(chips.filter(has_text="v3")).to_have_attribute("aria-pressed", "true")  # the worst version comes first
    metrics = page.locator("[data-test=metrics] tbody tr")
    expect(metrics).to_have_count(2)
    expect(metrics.first).to_contain_text("auc")
    expect(metrics.first.locator(".badge")).to_have_text("Red")
    expect(metrics.first).to_contain_text("green from 0.75 · red below 0.7")
    expect(page.locator("[data-test=model-alerts]")).to_contain_text("auc fell below 0.70")
    session.shot("model-overview")
    chips.filter(has_text="v2").click()
    expect(page.locator("[data-test=model-alerts]")).to_contain_text("No open alert in this version.")
    assert session.console == []


def test_a_card_opens_the_detail_tabs_follow_the_url_and_back_returns(session: Session, harness: Harness) -> None:
    page = session.page
    _open(session, harness)
    page.locator("[data-test=status-card]").filter(has_text="orders").click()
    page.locator("[data-test=open-detail]").click()
    expect(page.locator("[data-test=detail-title]")).to_have_text("orders")
    assert page.url.endswith("#/stability/orders")
    expect(page.locator("[data-test=chart] canvas")).to_be_visible()
    session.shot("detail-light")
    page.get_by_role("tab", name="Runs").click()
    assert page.url.endswith("#/stability/orders/runs")
    expect(page.locator("[data-test=panel-runs]")).to_be_visible()
    page.reload()
    expect(page.locator("[data-test=panel-runs]")).to_be_visible()  # a link opens the same view
    expect(page.get_by_role("tab", name="Runs")).to_have_attribute("aria-selected", "true")
    page.go_back()
    expect(page.locator("[data-test=panel-series]")).to_be_visible()
    page.go_back()
    expect(page.locator("[data-test=overview]")).to_be_visible()
    assert "#/" not in page.url
    assert session.console == []  # no console error and no CSP violation, ECharts included


def test_the_blocks_of_a_detail_load_in_parallel_each_behind_a_skeleton(session: Session, harness: Harness) -> None:
    harness.probe.delay = 0.5
    _open(session, harness, "/#/stability/orders")
    expect(session.page.locator("[data-test=series] .skeleton")).to_be_visible()
    expect(session.page.locator("[data-test=chart] canvas")).to_be_visible()
    assert harness.probe.peak >= 3
    assert {"series", "alerts", "runs", "marks"} <= set(harness.probe.reads)


def test_a_block_that_fails_shows_its_own_error_and_the_rest_still_render(session: Session, harness: Harness) -> None:
    def broken(*_args: object, **_kwargs: object) -> list:
        msg = "the marks table is unavailable"
        raise RuntimeError(msg)

    harness.stability.marks = broken  # type: ignore[method-assign]
    _detail(session, harness, "alerts")
    expect(session.page.locator("[data-test=alerts-table]")).to_be_visible()
    session.page.get_by_role("tab", name="Marks").click()
    expect(session.page.locator("[data-test=marks] .block-error")).to_be_visible()


def test_the_head_of_a_detail_states_its_facts_and_leads_to_the_forms(session: Session, harness: Harness) -> None:
    page = session.page
    _detail(session, harness, "series")
    head = page.locator(".detail-head")
    for text in ("Critical", "Criticality: high", "sales", "Gate: passed", "2026-01"):
        expect(head).to_contain_text(text)
    head.get_by_role("button", name="Reprocess periods").click()
    expect(page.locator("[data-test=reprocess-form] [name=periods]")).to_be_focused()
    head.get_by_role("button", name="Mark a period").click()
    expect(page.locator("[data-test=mark-form] [name=period]")).to_be_focused()
    page.locator("[data-test=marks-table]").get_by_role("button", name="Undo").click()
    expect(page.locator("[data-test=mark-form] [name=period]")).to_have_value("2025-04")
    expect(page.locator("[data-test=mark-form] [name=mark]")).to_have_value("unmark")
    page.locator("[data-test=back]").click()
    expect(page.locator("[data-test=overview]")).to_be_visible()


def test_dark_theme_toggles_and_is_remembered(session: Session, harness: Harness) -> None:
    page = session.page
    _open(session, harness)
    light = page.evaluate("getComputedStyle(document.querySelector('.page')).backgroundColor")
    page.locator("[data-test=theme]").click()
    expect(page.locator("html")).to_have_attribute("data-theme", "dark")
    assert page.evaluate("getComputedStyle(document.querySelector('.page')).backgroundColor") != light
    session.shot("overview-dark")
    page.reload()
    expect(page.locator("html")).to_have_attribute("data-theme", "dark")
    _detail(session, harness, "series")
    expect(page.locator("[data-test=chart] canvas")).to_be_visible()
    session.shot("detail-dark")
    assert session.console == []


def test_dates_are_local_with_the_iso_value_in_the_tooltip(session: Session, harness: Harness) -> None:
    _detail(session, harness, "runs")
    stamp = session.page.locator("[data-test=runs-table] time").first
    iso = stamp.get_attribute("title")
    assert iso == "2026-01-31T06:00:00+00:00" and stamp.inner_text() != iso and "T" not in stamp.inner_text()
    headers = session.page.locator("[data-test=runs-table] th").all_inner_texts()
    assert headers[0] == "Started" and "Latest period" in headers


def test_the_page_refreshes_on_its_own_and_pauses_while_hidden(session: Session, harness: Harness) -> None:
    page = session.page
    _open(session, harness, "/?refresh=1")

    def statuses() -> int:
        return harness.probe.reads.count("status")

    first = statuses()
    assert wait_for(lambda: statuses() > first, 4)
    page.evaluate("Object.defineProperty(document, 'hidden', { get: () => true, configurable: true })")
    page.wait_for_timeout(400)  # a refresh already under way finishes
    paused = statuses()
    page.wait_for_timeout(2300)
    assert statuses() == paused
    page.evaluate("Object.defineProperty(document, 'hidden', { get: () => false, configurable: true })")
    assert wait_for(lambda: statuses() > paused, 4)


def test_a_decision_posts_its_window_and_the_alert_turns_pending(session: Session, harness: Harness) -> None:
    page = session.page
    _detail(session, harness, "alerts")
    row = page.locator("[data-test=alerts-table] tbody tr").first
    row.click()  # the row becomes the focused alert, the target of the action bar, and opens its panel
    form = page.locator("[data-test=action-bar]")
    expect(page.locator("[data-test=selection]")).to_have_text("Focused: orders|amount|psi|2026-01")
    expect(form.locator("[name=valid_until]")).to_have_value("2026-02-08")  # the policy's default window
    form.locator("[name=reason]").fill("known promotion")
    form.get_by_role("button", name="Save decision").click()
    expect(page.locator("[data-test=alerts-table] .badge[data-status=pending]")).to_have_count(1)
    assert session.sent("/api/stability/action") == [
        {"alert_id": "orders|amount|psi|2026-01", "action": "ignore", "valid_until": "2026-02-08",
         "reason": "known promotion", "name": "orders", "seen": ""},
    ]  # fmt: skip
    assert wait_for(lambda: bool(harness.stability.decisions))  # the badge is optimistic: wait for the write
    assert harness.stability.decisions[0]["action"] == "risk_accepted"
    expect(form.get_by_role("button", name="Save decision")).to_be_enabled()  # the answer came: the form is new
    form.locator("[name=action][value=closed]").check()
    expect(form.locator("[name=valid_until]")).to_be_disabled()
    expect(form.locator("[name=resolution]")).to_be_visible()
    session.shot("alerts")


def test_ticked_alerts_get_one_bulk_decision(session: Session, harness: Harness) -> None:
    page = session.page
    _detail(session, harness, "alerts")
    expect(page.locator("[data-test=alerts-table] tbody tr")).to_have_count(2)
    for box in page.locator("[data-test=alerts-table] input[type=checkbox]").all():
        box.check()
    form = page.locator("[data-test=action-bar]")
    form.locator("[name=action][value=snooze]").check()
    expect(form.locator("[name=valid_until]")).to_have_value("2026-02-02")  # the policy's snooze default
    form.locator("[name=reason]").fill("batch")
    form.get_by_role("button", name="Save decision").click()
    expect(page.locator("[data-test=alerts-table] .badge[data-status=pending]")).to_have_count(2)
    [sent] = session.sent("/api/stability/actions")
    assert sent["decision"]["action"] == "snooze" and sent["decision"]["reason"] == "batch"
    assert [t["alert_id"] for t in sent["targets"]] == [
        "orders|amount|psi|2026-01", "orders|amount|mean|2025-12",
    ] and all(t["name"] == "orders" and t["seen"] == "" for t in sent["targets"])  # fmt: skip


def test_a_refused_decision_is_reported_and_the_form_keeps_its_input(session: Session, harness: Harness) -> None:
    _detail(session, harness, "alerts")
    form = session.page.locator("[data-test=action-bar]")
    form.locator("[name=reason]").fill("no id")
    form.get_by_role("button", name="Save decision").click()
    expect(session.page.locator("[data-test=notice]")).to_contain_text("pick an alert")
    expect(form.locator("[name=reason]")).to_have_value("no id")


def test_marks_and_unmarks_post_their_bodies(session: Session, harness: Harness) -> None:
    page = session.page
    _detail(session, harness, "marks")
    form = page.locator("[data-test=mark-form]")
    form.locator("[name=period]").fill("2025-05")
    form.locator("[name=mark]").select_option("excluded")
    form.locator("[name=reason]").fill("outage")
    form.get_by_role("button", name="Save mark").click()
    expect(page.locator("[data-test=marks-table] tbody tr")).to_have_count(2)
    form.locator("[name=period]").fill("2025-05")
    form.locator("[name=mark]").select_option("unmark")
    form.locator("[name=reason]").fill("back to normal")
    form.get_by_role("button", name="Save mark").click()
    expect(page.locator("[data-test=marks-table] tbody tr")).to_have_count(1)
    assert session.sent("/api/stability/mark")[0] == {
        "period": "2025-05", "mark": "excluded", "reason": "outage", "name": "orders", "seen": "",
    }  # fmt: skip
    [unmark] = session.sent("/api/stability/unmark")
    assert unmark["period"] == "2025-05" and "mark" not in unmark and unmark["seen"].startswith("m")


def test_reprocess_starts_the_job_with_the_periods(session: Session, harness: Harness) -> None:
    _detail(session, harness, "marks")
    form = session.page.locator("[data-test=reprocess-form]")
    form.locator("[name=periods]").fill("2026-01,2026-02..2026-03")
    form.get_by_role("button", name="Run job").click()
    assert wait_for(lambda: any(kind == "reprocess" for kind, _ in harness.stability.calls))
    assert session.sent("/api/stability/reprocess") == [{"periods": "2026-01,2026-02..2026-03"}]


def test_settings_preview_propose_and_a_second_person_approves(session: Session, harness: Harness) -> None:
    page = session.page
    _detail(session, harness, "settings")
    form = page.locator("[data-test=settings-form]")
    form.locator("[data-test=editor-advanced]").click()
    form.locator("[name=kind]").select_option("rule")
    form.locator("[name=key]").fill("amount-psi")
    form.locator("[name=body]").fill(RULE)
    form.locator("[name=reason]").fill("review")
    form.get_by_role("button", name="Preview").click()
    expect(page.locator("[data-test=settings-preview]")).to_contain_text("Direction:")
    form.get_by_role("button", name="Propose").click()
    expect(page.locator("[data-test=proposal-card]")).to_have_count(1)
    proposed = session.sent("/api/settings/propose")[0]
    assert proposed["monitor"] == "stability" and proposed["name"] == "orders" and proposed["seen"] == ""
    assert proposed["kind"] == "rule" and proposed["key"] == "amount-psi" and proposed["reason"] == "review"
    session.context.set_extra_http_headers({"x-forwarded-email": "bo@example.com"})  # not the author
    card = page.locator("[data-test=proposal-card]")
    card.locator("[data-test=card-reason]").fill("fine")
    card.get_by_role("button", name="Approve").click()
    expect(page.locator("[data-test=settings-pending]")).to_have_text("No proposal waits.")
    [approved] = session.sent("/api/settings/approve")
    assert approved["decision"] == "approve" and approved["reason"] == "fine" and approved["change_id"]
    expect(page.locator("[data-test=settings-effective] tbody tr")).to_have_count(1)


def test_the_author_cannot_approve_their_own_proposal(session: Session, harness: Harness) -> None:
    page = session.page
    _detail(session, harness, "settings")
    form = page.locator("[data-test=settings-form]")
    form.locator("[data-test=editor-advanced]").click()
    form.locator("[name=key]").fill("amount-psi")
    form.locator("[name=body]").fill(RULE)
    form.locator("[name=reason]").fill("review")
    form.get_by_role("button", name="Propose").click()
    card = page.locator("[data-test=proposal-card]")
    expect(card).to_have_count(1)
    card.locator("[data-test=card-reason]").fill("me")
    card.get_by_role("button", name="Approve").click()
    expect(card.locator("[data-test=card-error]")).to_be_visible()
    assert card.locator("[data-test=card-error]").inner_text() != ""


def test_a_model_replays_its_alerts_and_reruns_the_job(session: Session, harness: Harness) -> None:
    page = session.page
    _open(session, harness, "/#/model")
    page.locator("[data-test=status-card]").filter(has_text="v3").click()
    page.locator("[data-test=open-detail]").click()
    expect(page.locator("[data-test=detail-title]")).to_have_text("churn")
    tabs = page.locator("[role=tab]").all_inner_texts()
    assert any(t.startswith("Alerts") for t in tabs) and "Replay" in tabs and "Marks" not in tabs
    page.get_by_role("tab", name="Replay").click()
    form = page.locator("[data-test=replay-form]")
    form.locator("[name=as_of]").fill("2026-01-15")
    form.get_by_role("button", name="Preview").click()
    expect(page.locator("[data-test=replay-table] tbody tr")).to_have_count(1)
    expect(page.locator("[data-test=replay-table]")).to_contain_text("as of 2026-01-15")
    page.locator("[data-test=rerun-form]").get_by_role("button").click()
    expect(page.locator("[data-test=notice]")).to_have_text("started run 9 of job 42")
    assert [kind for kind, _ in harness.model.calls] == ["rerun"]
    assert session.console == []


def _preview(session: Session, harness: Harness) -> Page:
    _detail(session, harness, "replay", "model/churn")
    session.page.get_by_role("button", name="Preview").click()
    expect(session.page.locator("[data-test=replay-table]")).to_be_visible()
    return session.page


@pytest.mark.parametrize(
    ("cut", "none"),
    [
        (None, "The run would raise no alert."),
        ({"since": "2025-03", "partial": False}, "No alert among the results read since 2025-03."),
        ({"since": "2025-03", "partial": True}, "No alert among the results read of period 2025-03."),
    ],
    ids=["whole", "cut", "one period in part"],
)
def test_a_preview_says_there_is_no_alert_only_among_what_was_read(
    session: Session, harness: Harness, cut: dict | None, none: str
) -> None:
    harness.model.replay_empty, harness.model.replay_cut = True, cut
    page = _preview(session, harness)
    expect(page.locator("[data-test=replay-table]")).to_have_text(none)
    expect(page.locator("[data-test=replay-cut]")).to_have_count(1 if cut else 0)
    assert session.console == []


@pytest.mark.parametrize(
    ("partial", "read"), [(False, "since 2025-03"), (True, "of period 2025-03")], ids=["periods", "one in part"]
)
def test_a_cut_preview_that_could_judge_nothing_says_so(
    session: Session,
    harness: Harness,
    partial: bool,  # noqa: FBT001 - a case of the table
    read: str,
) -> None:
    harness.model.replay_empty = True
    harness.model.replay_cut = {"since": "2025-03", "partial": partial, "unjudged": True}
    page = _preview(session, harness)
    expect(page.locator("[data-test=replay-cut]")).to_have_text(
        f"The results read {read} could not be judged: none comes from a finished run. Older periods were left out."
    )
    expect(page.locator("[data-test=replay-table]")).to_have_text(
        "Nothing was judged, so whether there is an alert is not known."
    )
    assert session.console == []


def test_a_cut_preview_says_what_its_alerts_could_not_see(session: Session, harness: Harness) -> None:
    harness.model.replay_cut = {"since": "2025-03", "partial": False}
    harness.model.replay_unseen = ["start", "recurrence"]
    page = _preview(session, harness)
    expect(page.locator("[data-test=replay-cut]")).to_contain_text("Only the results since 2025-03 were read")
    unseen = page.locator("[data-test=replay-unseen]")
    expect(unseen).to_contain_text("It may have been open before the periods read")
    expect(unseen).to_contain_text("Whether it is a recurrence could not be told.")
    assert session.console == []


@pytest.mark.parametrize("older", [False, True], ids=["toWellFormed", "a browser without it"])
def test_a_name_with_half_a_character_still_draws_the_overview_and_the_detail(
    session: Session,
    harness: Harness,
    older: bool,  # noqa: FBT001 - a case of the table
) -> None:
    page = session.page
    if older:
        page.add_init_script("delete String.prototype.toWellFormed")
    name = "ord\ud800ers"
    harness.stability.judge(0, dataset=name)
    for alert in harness.stability.alerts("orders"):
        harness.stability.add_alert(name, "half|" + str(alert["alert_id"]), severity="red", message="half a name")
    _open(session, harness)
    card = page.locator("[data-test=status-card]").filter(has_text="ers").first
    card.click()
    page.locator("[data-test=open-detail]").click()
    expect(page.locator("[data-test=detail]")).to_be_visible()
    assert page.url.endswith("#/stability/ord%EF%BF%BDers")  # U+FFFD stands where the half was
    assert session.console == []


@pytest.mark.parametrize(
    ("address", "title"),
    [
        ("/#/50%", None),
        ("/#/model/50%", "50%"),
        ("/#/model/50%25", "50%"),
        ("/#/%E0%A4%A", None),
        ("/#/model/%ED%A0%80", "%ED%A0%80"),
    ],
)
def test_an_address_that_cannot_be_decoded_is_used_as_written_and_the_app_goes_on(
    session: Session, harness: Harness, address: str, title: str | None
) -> None:
    page = session.page
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    _open(session, harness, address)
    if title is None:  # an address it does not know: the first monitor's overview
        expect(page.locator("[data-test=status-card]")).to_have_count(2)
    else:
        expect(page.locator("[data-test=detail-title]")).to_have_text(title)
    page.evaluate("location.hash = '#/stability/orders'")
    expect(page.locator("[data-test=detail-title]")).to_have_text("orders")
    page.evaluate("location.hash = '#/model/100%'")
    expect(page.locator("[data-test=detail-title]")).to_have_text("100%")
    assert errors == []
