"""The guided settings editor in a real browser, offline: form, readable preview, chart overlay and approval."""
# ruff: noqa: PT018 - dense assertions over a page's visible state

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest
from playwright.sync_api import expect

from bricksmith.monitor import settings_ops
from bricksmith.monitor.settings import Change, propose
from tests.fixtures.settings_table import change

if TYPE_CHECKING:
    from tests.fixtures.app_browser import Session
    from tests.unit.app.browser.harness import Harness

OPTION = "(sel) => echarts.getInstanceByDom(document.querySelector(sel)).getOption()"
RULE = {"id": "amount-psi", "metric": "psi", "column": "amount", "limits": {"green": 0.1, "red": 0.25}}


def _seed(harness: Harness, monitor: str, entity: str, setting: tuple[str, str, object]) -> None:
    """Hold one setting in effect, as an earlier author's applied row."""
    kind, key, body = setting
    change = Change(monitor=monitor, entity=entity, kind=kind, key=key, body=body, reason="seed", effective_from="")
    row = propose(harness.settings.rows(), change, author="seed@example.org", created_at="2026-01-01T00:00:00+00:00")
    harness.settings.held.append({**row, "state": "applied"})


def _open(session: Session, harness: Harness, entity: str = "stability/orders") -> Any:  # noqa: ANN401 - the form locator
    session.open(f"{harness.url}/#/{entity}/settings")
    form = session.page.locator("[data-test=settings-form]")
    expect(form).to_be_visible()
    return form


def _fill(form: Any, **fields: str) -> None:  # noqa: ANN401 - a locator
    for name, value in fields.items():
        form.locator(f"[data-field={name}]").fill(value)
    form.locator("[name=reason]").fill("review")


def _option(session: Session, selector: str) -> dict[str, Any]:
    session.page.wait_for_selector(f"{selector} canvas")
    return session.page.evaluate(OPTION, selector)


def test_the_form_shows_the_value_in_effect_for_the_chosen_kind_and_key(session: Session, harness: Harness) -> None:
    _seed(harness, "stability", "orders", ("rule", "amount-psi", RULE))
    form = _open(session, harness)
    form.locator("[name=key]").fill("amount-psi")
    expect(form.locator("[data-test=editor-current]")).to_contain_text('"red":0.25')
    expect(form.locator("[data-field=green]")).to_have_value("0.1")
    expect(form.locator("[data-field=red]")).to_have_value("0.25")
    expect(form.locator("[data-field=metric]")).to_have_value("psi")
    form.locator("[name=kind]").select_option("persistence")
    expect(form.locator("[data-field=close_after]")).to_be_visible()
    expect(form.locator("[data-test=editor-current]")).to_contain_text("defaults apply")


def test_the_advanced_toggle_shows_the_same_value_as_json(session: Session, harness: Harness) -> None:
    _seed(harness, "stability", "orders", ("rule", "amount-psi", RULE))
    form = _open(session, harness)
    form.locator("[name=key]").fill("amount-psi")
    form.locator("[data-field=red]").fill("0.3")
    form.locator("[data-test=editor-advanced]").click()
    assert json.loads(form.locator("[name=body]").input_value())["limits"]["red"] == 0.3
    form.locator("[name=body]").fill(json.dumps({**RULE, "limits": {"green": 0.1, "red": 0.35}}))
    form.locator("[data-test=editor-advanced]").click()
    expect(form.locator("[data-field=red]")).to_have_value("0.35")


def test_a_preview_reads_as_a_diff_a_direction_and_lists_and_draws_the_proposed_limits(
    session: Session, harness: Harness
) -> None:
    _seed(harness, "model", "churn", ("limits", "psi", {"green": 0.1, "red": 0.25, "direction": "higher"}))
    form = _open(session, harness, "model/churn")
    form.locator("[name=kind]").select_option("limits")
    form.locator("[name=key]").fill("psi")
    _fill(form, green="0.05", red="0.08")
    form.get_by_role("button", name="Preview").click()
    panel = session.page.locator("[data-test=settings-preview]")
    expect(panel.locator("[data-test=preview-direction]")).to_contain_text("tighten")
    expect(panel.locator("[data-test=preview-compare]")).to_contain_text("Proposed")
    expect(panel.locator("[data-test=preview-diff]")).to_contain_text("green")
    expect(panel.locator("[data-test=preview-opened]")).to_contain_text("Alerts opened")
    expect(panel.locator("[data-test=preview-closed]")).to_contain_text("Alerts closed")
    assert panel.locator("[data-test=preview-changes] tbody tr").count() > 0
    chart = _option(session, "[data-test=preview-chart]")
    names = [s["name"] for s in chart["series"]]
    assert "Proposed green limit" in names and "Proposed red limit" in names and "Changed by proposal" in names
    proposed = next(s for s in chart["series"] if s["name"] == "Proposed red limit")
    assert {d if not isinstance(d, dict) else d["value"] for d in proposed["data"]} == {0.08}
    changed = next(s for s in chart["series"] if s["name"] == "Changed by proposal")
    assert len(changed["data"]) > 0
    session.shot("preview")
    assert session.console == []


def test_a_relax_preview_says_it_needs_an_approver(session: Session, harness: Harness) -> None:
    _seed(harness, "stability", "orders", ("rule", "amount-psi", RULE))
    form = _open(session, harness)
    form.locator("[name=key]").fill("amount-psi")
    _fill(form, red="0.4")
    form.get_by_role("button", name="Preview").click()
    expect(session.page.locator("[data-test=preview-direction]")).to_contain_text("relax")
    expect(session.page.locator("[data-test=preview-direction]")).to_contain_text("needs an approver")
    expect(session.page.locator("[data-test=preview-diff]")).to_contain_text("limits.red")


def test_an_invalid_value_shows_the_servers_message_by_its_field(session: Session, harness: Harness) -> None:
    form = _open(session, harness, "model/churn")
    form.locator("[name=kind]").select_option("limits")
    form.locator("[name=key]").fill("psi")
    _fill(form, red="0.2")  # no green
    form.get_by_role("button", name="Preview").click()
    message = session.page.locator("[data-test=error-green]")
    expect(message).to_contain_text("limits need green and red")
    assert session.sent("/api/settings/preview")[0]["kind"] == "limits"
    assert session.page.locator("[data-test=settings-preview]").count() == 0


def test_propose_posts_the_same_body_as_before(session: Session, harness: Harness) -> None:
    _seed(harness, "stability", "orders", ("rule", "amount-psi", RULE))
    form = _open(session, harness)
    form.locator("[name=key]").fill("amount-psi")
    _fill(form, red="0.4")
    form.get_by_role("button", name="Preview").click()
    expect(session.page.locator("[data-test=settings-preview]")).to_be_visible()
    form.get_by_role("button", name="Propose").click()
    expect(session.page.locator("[data-test=proposal-card]")).to_have_count(1)
    [sent] = session.sent("/api/settings/propose")
    assert set(sent) == {"monitor", "name", "kind", "key", "body", "reason", "seen"}
    assert sent["monitor"] == "stability" and sent["name"] == "orders" and sent["kind"] == "rule"
    assert sent["key"] == "amount-psi" and sent["reason"] == "review" and sent["seen"]
    assert json.loads(sent["body"]) == {**RULE, "limits": {"green": 0.1, "red": 0.4}}


def test_a_relax_proposal_waits_its_author_cannot_approve_it_and_another_user_can(
    session: Session, harness: Harness
) -> None:
    page = session.page
    _seed(harness, "stability", "orders", ("rule", "amount-psi", RULE))
    form = _open(session, harness)
    form.locator("[name=key]").fill("amount-psi")
    _fill(form, red="0.4")
    form.get_by_role("button", name="Preview").click()
    expect(page.locator("[data-test=settings-preview]")).to_be_visible()
    form.get_by_role("button", name="Propose").click()
    card = page.locator("[data-test=proposal-card]")
    expect(card).to_have_count(1)
    expect(card).to_contain_text("amount-psi")
    panes = card.locator(".compare > div")
    expect(panes.nth(0)).to_contain_text("red: 0.25")
    expect(panes.nth(1)).to_contain_text("red: 0.4")
    expect(panes.nth(1).locator("strong")).to_have_text(["0.4"])  # only what changes is in bold
    expect(card.locator("[data-test=own-proposal]")).to_be_visible()
    card.locator("[data-test=card-reason]").fill("mine")
    card.get_by_role("button", name="Approve").click()
    expect(card.locator("[data-test=card-error]")).to_be_visible()
    assert card.locator("[data-test=card-error]").inner_text() != ""
    session.context.set_extra_http_headers({"x-forwarded-email": "bo@example.com"})
    card.locator("[data-test=card-reason]").fill("fine")
    card.get_by_role("button", name="Approve").click()
    expect(page.locator("[data-test=settings-pending]")).to_have_text("No proposal waits.")
    history = page.locator("[data-test=settings-history] li")
    assert history.count() == 3
    assert [s["decision"] for s in session.sent("/api/settings/approve")] == ["approve", "approve"]
    session.shot("approved")


def test_a_settings_table_longer_than_one_read_says_so_and_claims_no_default(
    session: Session, harness: Harness
) -> None:
    form = _open(session, harness, "model/churn")
    expect(session.page.locator("[data-test=settings-cut]")).to_have_count(0)
    expect(session.page.locator("[data-test=settings-effective]")).to_contain_text("the defaults apply")
    harness.settings.since = "2026-01-05T00:00:00+00:00"
    session.page.reload()
    expect(session.page.locator("[data-test=settings-cut]")).to_contain_text("Only the changes written since")
    expect(session.page.locator("[data-test=settings-effective]")).to_contain_text(
        "Nothing set among the changes that were read."
    )
    expect(session.page.locator("[data-test=settings-pending]")).to_contain_text("among the changes that were read")
    form.locator("[name=kind]").select_option("limits")
    form.locator("[name=key]").fill("psi")
    _fill(form, green="0.05", red="0.08")
    form.get_by_role("button", name="Preview").click()
    expect(session.page.locator("[data-test=settings-preview] [data-test=settings-cut]")).to_be_visible()


@pytest.mark.parametrize("limit", [4, 3, 1], ids=["whole", "cut", "one"])
def test_a_long_table_lists_a_part_of_its_history_and_all_that_applies_and_waits(
    session: Session, harness: Harness, monkeypatch: pytest.MonkeyPatch, limit: int
) -> None:
    orders = ("stability", "orders")
    harness.settings.held.extend([
        change(orders, "amount-psi", "applied", "2026-01-01"), change(orders, "old", "proposed", "2026-01-02"),
        *(change(orders, "noise", "rejected", f"2026-01-0{day}") for day in (3, 4)),
    ])  # fmt: skip
    monkeypatch.setattr(settings_ops, "_LIMIT", limit)
    form = _open(session, harness)
    page = session.page
    expect(page.locator("[data-test=settings-history] li")).to_have_count(limit)
    expect(page.locator("[data-test=history-cut]")).to_have_count(0 if limit == 4 else 1)
    if limit < 4:
        expect(page.locator("[data-test=history-cut]")).to_contain_text("Only the changes written since")
        expect(page.locator("[data-test=history-cut]")).to_contain_text("are listed: there are older ones.")
    expect(page.locator("[data-test=settings-cut]")).to_have_count(0)
    expect(page.locator("[data-test=settings-effective] tbody tr")).to_have_count(1)
    expect(page.locator("[data-test=proposal-card]")).to_have_count(1)
    form.locator("[name=key]").fill("amount-psi")
    expect(form.locator("[data-field=red]")).to_have_value("0.5")


_CUT = "2026-01-05T00:00:00+00:00"
_READ = "among the changes that were read"


def _open_a_first_value(session: Session, harness: Harness, since: str) -> Any:  # noqa: ANN401 - the form locator
    """Open the tab where a proposal waits for a value with nothing in effect, the form on that value."""
    _seed(harness, "model", "churn", ("limits", "psi", {"green": 0.2, "red": 0.35, "reference": None}))
    harness.settings.held[-1]["state"] = "proposed"
    harness.settings.since = since
    form = _open(session, harness, "model/churn")
    form.locator("[name=kind]").select_option("limits")
    form.locator("[name=key]").fill("psi")
    return form


@pytest.mark.parametrize(
    ("since", "words"), [("", "the default"), (_CUT, f"nothing found {_READ}")], ids=["whole", "cut"]
)
def test_the_card_says_a_default_is_in_effect_only_after_a_whole_read(
    session: Session, harness: Harness, since: str, words: str
) -> None:
    _open_a_first_value(session, harness, since)
    sides = session.page.locator("[data-test=proposal-card] .compare > div")
    expect(sides.first).to_have_text("In effect" + words)
    expect(sides.last).to_contain_text("reference: the default")  # a proposed value left out keeps its words


@pytest.mark.parametrize(
    ("since", "words"), [("", "the default"), (_CUT, f"nothing found {_READ}")], ids=["whole", "cut"]
)
def test_the_preview_says_a_default_is_in_effect_only_after_a_whole_read(
    session: Session, harness: Harness, since: str, words: str
) -> None:
    form = _open_a_first_value(session, harness, since)
    _fill(form, green="0.05", red="0.08")
    form.get_by_role("button", name="Preview").click()
    sides = session.page.locator("[data-test=preview-compare] > div")
    expect(sides.first).to_have_text("In effect" + words)
    expect(sides.last).to_contain_text("green: 0.05")


@pytest.mark.parametrize(
    ("since", "words"),
    [
        ("", "Nothing in effect for this value: the defaults apply."),
        (_CUT, f"Nothing in effect was found for this value {_READ}."),
    ],
    ids=["whole", "cut"],
)
def test_the_form_says_the_defaults_apply_only_after_a_whole_read(
    session: Session, harness: Harness, since: str, words: str
) -> None:
    form = _open_a_first_value(session, harness, since)
    expect(form.locator("[data-test=editor-current]")).to_have_text(words)


def test_a_value_found_reads_the_same_in_a_cut_and_in_a_whole_read(session: Session, harness: Harness) -> None:
    _seed(harness, "model", "churn", ("limits", "psi", {"green": 0.1, "red": 0.25}))
    harness.settings.since = "2026-01-01T00:00:00+00:00"
    form = _open(session, harness, "model/churn")
    form.locator("[name=kind]").select_option("limits")
    form.locator("[name=key]").fill("psi")
    expect(form.locator("[data-test=editor-current]")).to_contain_text('In effect: {"')
    _fill(form, green="0.05", red="0.08")
    form.get_by_role("button", name="Preview").click()
    expect(session.page.locator("[data-test=preview-compare] > div").first).to_contain_text("green: 0.1")


def test_a_removal_found_in_a_cut_read_is_still_the_default(session: Session, harness: Harness) -> None:
    _seed(harness, "stability", "orders", ("rule", "amount-psi", None))
    harness.settings.since = "2026-01-01T00:00:00+00:00"
    form = _open(session, harness)
    form.locator("[name=key]").fill("amount-psi")
    expect(form.locator("[data-test=editor-current]")).to_contain_text("In effect: null from")
    _fill(form, metric="psi", column="amount", green="0.1", red="0.25")
    form.get_by_role("button", name="Preview").click()
    expect(session.page.locator("[data-test=preview-compare] > div").first).to_have_text("In effectthe default")


def _preview_json(session: Session, harness: Harness, setting: tuple[str, str], text: str) -> Any:  # noqa: ANN401
    """Preview ``text`` as the JSON value of a kind and key of the model, and return the preview."""
    form = _open(session, harness, "model/churn")
    form.locator("[name=kind]").select_option(setting[0])
    if setting[1]:
        form.locator("[name=key]").fill(setting[1])
    form.locator("[data-test=editor-advanced]").click()
    form.locator("[name=body]").fill(text)
    form.locator("[name=reason]").fill("review")
    form.get_by_role("button", name="Preview").click()
    panel = session.page.locator("[data-test=settings-preview]")
    expect(panel).to_be_visible()
    return panel


_SAME = "No difference from the value in effect."
_UNKNOWN = f"Nothing in effect was found {_READ}, so the difference is not known."


_UNJUDGED = "No field differs from the value in effect, but the colours do: with null this metric is not judged."


@pytest.mark.parametrize(
    ("setting", "since", "said"),
    [
        (("rule", "churn-psi"), "", _SAME),
        (("rule", "churn-psi"), _CUT, _UNKNOWN),
        (("limits", "psi"), "", _UNJUDGED),  # the replay takes the colour of every stored result
        (("limits", "psi"), _CUT, _UNKNOWN),
        (("limits", "ks"), "", _SAME),  # no stored result has this metric, so no colour changes
    ],
    ids=["rule-whole", "rule-cut", "limits-whole", "limits-cut", "limits-no-result"],
)
def test_a_removal_with_nothing_found_is_no_difference_only_after_a_whole_read(
    session: Session, harness: Harness, setting: tuple[str, str], since: str, said: str
) -> None:
    harness.settings.since = since
    panel = _preview_json(session, harness, setting, "null")
    expect(panel).to_contain_text(said)
    for other in {_SAME, _UNKNOWN, _UNJUDGED} - {said}:
        expect(panel).not_to_contain_text(other)


def test_null_limits_with_no_series_read_do_not_say_that_nothing_differs(
    session: Session, harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(harness.model, "read_series", None)
    panel = _preview_json(session, harness, ("limits", "psi"), "null")
    expect(panel).to_contain_text("No field differs from the value in effect. Whether the colours do is not known.")
    expect(panel).not_to_contain_text(_SAME)


def test_a_removal_of_a_removal_found_in_a_cut_read_is_no_difference(session: Session, harness: Harness) -> None:
    _seed(harness, "model", "churn", ("rule", "churn-psi", None))
    harness.settings.since = _CUT
    panel = _preview_json(session, harness, ("rule", "churn-psi"), "null")
    expect(panel).to_contain_text(_SAME)
    expect(panel).to_contain_text("No stored result changes colour.")


@pytest.mark.parametrize("since", ["", _CUT], ids=["whole", "cut"])
def test_removing_a_rule_not_found_changes_nothing_only_after_a_whole_read(
    session: Session, harness: Harness, since: str
) -> None:
    harness.settings.since = since
    panel = _preview_json(session, harness, ("rule", "churn-psi"), "null")
    nothing = panel.get_by_text("No stored result changes colour.")
    note = panel.locator("[data-test=preview-note]")
    if since:
        expect(note).to_contain_text(f"is not known: no rule in effect was found {_READ}.")
        expect(nothing).to_have_count(0)
        expect(panel.locator("[data-test=preview-opened]")).to_have_count(0)
    else:
        expect(nothing).to_be_visible()
        expect(note).to_have_count(0)


@pytest.mark.parametrize("since", ["", _CUT], ids=["whole", "cut"])
def test_a_first_rule_says_after_a_cut_that_only_its_own_results_were_replayed(
    session: Session, harness: Harness, since: str
) -> None:
    harness.settings.since = since
    rule = {"id": "churn-psi", "metric": "psi", "limits": {"green": 0.1, "red": 0.25}}
    panel = _preview_json(session, harness, ("rule", "churn-psi"), json.dumps(rule))
    expect(panel.locator("[data-test=preview-opened]")).to_be_visible()
    expect(panel.locator("[data-test=preview-only-covered]")).to_have_count(1 if since else 0)


@pytest.mark.parametrize(
    ("since", "seeded", "said"),
    [("", False, False), (_CUT, False, True), (_CUT, True, False)],
    ids=["whole", "cut", "cut, persistence found"],
)
@pytest.mark.parametrize(
    ("setting", "text"),
    [(("persistence", ""), '{"red": 2}'), (("limits", "psi"), '{"green": 0.1, "red": 0.25}')],
    ids=["persistence", "limits"],
)
def test_the_alerts_name_the_default_persistence_when_a_cut_read_found_none(  # noqa: PLR0913 - the cases of a table
    session: Session, harness: Harness, setting: tuple[str, str], text: str, since: str, *, seeded: bool, said: bool
) -> None:
    if seeded:
        _seed(harness, "model", "churn", ("persistence", "", {"red": 3}))
    harness.settings.since = since
    panel = _preview_json(session, harness, setting, text)
    expect(panel.locator("[data-test=preview-opened]")).to_be_visible()
    note = panel.locator("[data-test=preview-persistence]")
    expect(note).to_have_count(1 if said else 0)
    if said:
        whose = "The alerts before the change" if setting[0] == "persistence" else "The alerts"
        after = " The ones after it were replayed with the proposed one." if setting[0] == "persistence" else ""
        expect(note).to_have_text(
            f"{whose} were replayed with the default persistence: none in effect was found {_READ}.{after}"
        )


@pytest.mark.parametrize(("since", "words"), [("", "(unchanged)"), (_CUT, "(left out)")], ids=["whole", "cut"])
def test_an_empty_choice_is_unchanged_only_after_a_whole_read(
    session: Session, harness: Harness, since: str, words: str
) -> None:
    harness.settings.since = since
    form = _open(session, harness)
    form.locator("[name=key]").fill("amount-psi")
    expect(form.locator("[data-field=direction] option").first).to_have_text(words)


# ---- the keys the form does not show -------------------------------------------------------------------------------

SCALED = {
    "green": -0.1,
    "red": -0.2,
    "direction": "lower",
    "kind": "relative",
    "center": 0.0,
    "reference": "development",
}
SCOPED = {
    **RULE,
    "segment": "web",
    "valid_from": "2025-01-01",
    "limits": {**RULE["limits"], "kind": "absolute", "center": 0},
}
DIGEST = {"on": ["opened", "escalated"], "digest": True, "top": 3}


def _sent_body(session: Session, form: Any) -> Any:  # noqa: ANN401 - a locator and a JSON value
    """Preview the form and return the value it sent."""
    form.locator("[name=reason]").fill("review")
    form.get_by_role("button", name="Preview").click()
    expect(session.page.locator("[data-test=settings-preview]")).to_be_visible()
    return json.loads(session.sent("/api/settings/preview")[-1]["body"])


@pytest.mark.parametrize(
    ("entity", "setting", "edit", "sent"),
    [
        ("model/churn", ("limits", "psi", SCALED), {"red": "-0.3"}, {**SCALED, "red": -0.3}),
        (
            "stability/orders",
            ("rule", "amount-psi", SCOPED),
            {"red": "0.4"},
            {**SCOPED, "limits": {**SCOPED["limits"], "red": 0.4}},
        ),
        ("stability/orders", ("notify", "", DIGEST), {}, DIGEST),
    ],
    ids=["limits", "rule", "notify"],
)
def test_a_proposal_keeps_the_keys_the_form_does_not_show(  # noqa: PLR0913, PLR0917 - the cases of a table
    session: Session, harness: Harness, entity: str, setting: tuple[str, str, Any], edit: dict[str, str], sent: object
) -> None:
    _seed(harness, *entity.split("/"), setting)  # pyright: ignore[reportCallIssue, reportArgumentType]
    form = _open(session, harness, entity)
    form.locator("[name=kind]").select_option(setting[0])
    if setting[1]:
        form.locator("[name=key]").fill(setting[1])
    for name, value in edit.items():
        form.locator(f"[data-field={name}]").fill(value)
    assert _sent_body(session, form) == sent
    expect(session.page.locator("[data-test=preview-gone]")).to_have_count(0)
    expect(session.page.locator("[data-test=editor-unknown]")).to_have_count(0)


def test_keys_typed_as_json_stay_after_going_back_to_the_fields(session: Session, harness: Harness) -> None:
    _seed(harness, "model", "churn", ("limits", "psi", {"green": 0.1, "red": 0.25}))
    form = _open(session, harness, "model/churn")
    form.locator("[name=kind]").select_option("limits")
    form.locator("[name=key]").fill("psi")
    form.locator("[data-test=editor-advanced]").click()
    form.locator("[name=body]").fill(json.dumps(SCALED))
    form.locator("[data-test=editor-advanced]").click()
    form.locator("[data-field=red]").fill("-0.4")
    assert _sent_body(session, form) == {**SCALED, "red": -0.4}
    form.locator("[name=key]").fill("auc")  # what was written and typed stays with another id
    expect(form.locator("[data-field=green]")).to_have_value("-0.1")
    assert _sent_body(session, form) == {**SCALED, "red": -0.4}
    form.locator("[name=kind]").select_option("persistence")  # another kind starts clean
    expect(form.locator("[data-field=red]")).to_have_value("")


def test_turning_a_notification_off_names_the_keys_that_go_with_it(session: Session, harness: Harness) -> None:
    _seed(harness, "stability", "orders", ("notify", "", DIGEST))
    form = _open(session, harness)
    form.locator("[name=kind]").select_option("notify")
    form.locator("[data-field=enabled]").select_option("false")
    assert _sent_body(session, form) is False
    expect(session.page.locator("[data-test=preview-gone]")).to_have_text(
        "This change drops these keys of the value in effect, which the form does not show: on, digest, top."
    )


def test_a_change_whose_json_leaves_out_a_key_in_effect_names_it(session: Session, harness: Harness) -> None:
    _seed(harness, "model", "churn", ("limits", "psi", SCALED))
    panel = _preview_json(session, harness, ("limits", "psi"), '{"green": 0.1, "red": 0.2, "center": 0}')
    expect(panel.locator("[data-test=preview-gone]")).to_have_text(
        "This change drops these keys of the value in effect, which the form does not show: kind, reference."
    )


@pytest.mark.parametrize("since", ["", _CUT], ids=["whole", "cut"])
def test_a_value_in_effect_that_is_not_known_is_said_in_the_form_and_the_preview_names_the_keys(
    session: Session, harness: Harness, since: str
) -> None:
    form = _open_a_first_value(session, harness, since)
    told, gone = form.locator("[data-test=editor-unknown]"), session.page.locator("[data-test=preview-gone]")
    _fill(form, green="0.05", red="0.08")
    if since:  # before anything is sent
        expect(told).to_contain_text("The value in effect is not known, so this form does not start from it")
        expect(told).to_contain_text("(JSON): kind, center, reference.")
    else:
        expect(told).to_have_count(0)
    assert _sent_body(session, form) == {"green": 0.05, "red": 0.08}
    if since:
        expect(gone).to_have_text(
            "The value in effect is not known. If it has any of these keys, this change drops them: "
            "kind, center, reference."
        )
    else:
        expect(gone).to_have_count(0)
    form.locator("[data-test=editor-advanced]").click()
    form.locator("[name=body]").fill('{"green": 0.05, "red": 0.08, "kind": "control"}')  # a key that is written stays
    if since:
        expect(told).to_contain_text("(JSON): center, reference.")
    form.locator("[name=body]").fill('{"green": 0.05, "re')
    expect(told).to_have_count(1 if since else 0)


def test_a_limits_value_a_read_did_not_reach_is_told_unknown_with_the_real_bound(
    session: Session, harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    churn = ("model", "churn")
    old = {**change(churn, "psi", "applied", "2026-01-01"), "kind": "limits", "body": json.dumps(SCALED)}
    harness.settings.held.extend([old, change(churn, "other", "applied", "2026-01-02")])
    monkeypatch.setattr(settings_ops, "_LIMIT", 1)
    form = _open(session, harness, "model/churn")
    form.locator("[name=kind]").select_option("limits")
    expect(form.locator("[data-test=editor-unknown]")).to_have_count(0)  # no metric was chosen yet
    form.locator("[name=key]").fill("psi")
    told = form.locator("[data-test=editor-unknown]")
    expect(told).to_be_visible()
    form.locator("[name=kind]").select_option("persistence")  # a kind with no hidden key: a short text, on its own line
    expect(told).to_contain_text("what you leave empty is left out of the proposal.")
    expect(told).not_to_contain_text("(JSON)")
    text, button = told.bounding_box(), form.locator("[data-test=editor-advanced]").bounding_box()
    assert text and button and button["y"] >= text["y"] + text["height"]
    monkeypatch.setattr(settings_ops, "_LIMIT", 2)
    session.page.reload()
    form.locator("[name=kind]").select_option("limits")
    form.locator("[name=key]").fill("psi")
    expect(form.locator("[data-field=green]")).to_have_value("-0.1")
    expect(form.locator("[data-test=editor-unknown]")).to_have_count(0)


def test_a_null_value_says_what_it_does_in_the_preview_and_on_the_card(session: Session, harness: Harness) -> None:
    for setting in (("limits", "ks"), ("rule", "churn-psi")):  # removals in effect
        _seed(harness, "model", "churn", (*setting, None))
    for setting in (("limits", "psi"), ("rule", "churn-psi")):  # removals that wait
        _seed(harness, "model", "churn", (*setting, None))
        harness.settings.held[-1]["state"] = "proposed"
    form = _open(session, harness, "model/churn")
    history = session.page.locator("[data-test=settings-history] li")
    expect(history.filter(has_text="limits · ks").locator("code")).to_have_text("not judged")
    expect(history.filter(has_text="limits · psi").locator("code")).to_have_text("not judged")
    expect(history.filter(has_text="rule · churn-psi").locator("code")).to_have_text(["the default"] * 2)
    cards = session.page.locator("[data-test=proposal-card] .compare")
    expect(cards.filter(has_text="not judged")).to_have_text("In effectthe defaultProposednot judged")
    expect(cards.filter(has_not_text="not judged")).to_have_text("In effectthe defaultProposedthe default")
    form.locator("[data-test=editor-advanced]").click()
    form.locator("[name=reason]").fill("review")
    sides = session.page.locator("[data-test=preview-compare] > div")
    for kind, key, held, proposed in (
        ("limits", "psi", "the default", "not judged"),
        ("limits", "ks", "not judged", "not judged"),
        ("rule", "churn-psi", "the default", "the default"),
    ):
        form.locator("[name=kind]").select_option(kind)
        form.locator("[name=key]").fill(key)
        form.locator("[name=body]").fill("null")
        form.get_by_role("button", name="Preview").click()
        expect(sides.first).to_have_text("In effect" + held)
        expect(sides.last).to_have_text("Proposed" + proposed)


# ---- what is sent, and what stays while the id is typed -------------------------------------------------------------


def _preview_sent(session: Session, form: Any) -> str:  # noqa: ANN401 - a locator
    """Preview the form, accepted or refused, and return the text of the value it sent."""
    form.locator("[name=reason]").fill("review")
    with session.page.expect_response(lambda r: r.url.endswith("/api/settings/preview")):
        form.get_by_role("button", name="Preview").click()
    return session.sent("/api/settings/preview")[-1]["body"]


@pytest.mark.parametrize(
    ("entity", "kinds"),
    [
        (
            "stability/orders",
            [
                ("rule", "red", "3", {"id": "r", "limits": {"red": 3}}, {"id": "r"}),
                ("persistence", "red", "3", {"red": 3}, {}),
                ("owner", "owner", "ana", {"owner": "ana"}, {}),
            ],
        ),
        (
            "model/churn",
            [
                ("limits", "red", "3", {"red": 3}, {}),
                ("rule", "metric", "psi", {"id": "r", "metric": "psi"}, {"id": "r"}),
                ("persistence", "close_after", "2", {"close_after": 2}, {}),
            ],
        ),
    ],
    ids=["stability", "model"],
)
def test_a_field_never_filled_or_emptied_is_not_sent(
    session: Session, harness: Harness, entity: str, kinds: list[tuple[str, str, str, object, object]]
) -> None:
    form = _open(session, harness, entity)
    for kind, field, value, filled, emptied in kinds:
        form.locator("[name=kind]").select_option(kind)
        if kind in {"rule", "limits"}:
            form.locator("[name=key]").fill("r")
        form.locator(f"[data-field={field}]").fill(value)
        assert json.loads(_preview_sent(session, form)) == filled
        form.locator(f"[data-field={field}]").fill("")
        assert json.loads(_preview_sent(session, form)) == emptied


def test_a_box_ticked_and_unticked_says_false_only_over_a_value_in_effect(session: Session, harness: Harness) -> None:
    form = _open(session, harness)
    form.locator("[name=kind]").select_option("persistence")
    box = form.locator("[data-field=immediate_red]")
    box.check()
    assert json.loads(_preview_sent(session, form)) == {"immediate_red": True}
    box.uncheck()
    assert json.loads(_preview_sent(session, form)) == {}
    _seed(harness, "stability", "orders", ("persistence", "", {"immediate_red": True, "red": 2}))
    session.page.reload()
    form.locator("[name=kind]").select_option("persistence")
    box.uncheck()
    assert json.loads(_preview_sent(session, form)) == {"immediate_red": False, "red": 2}


def test_a_null_written_in_the_json_goes_as_written_and_a_number_too_large_is_refused(
    session: Session, harness: Harness
) -> None:
    form = _open(session, harness, "model/churn")
    form.locator("[name=kind]").select_option("limits")
    form.locator("[name=key]").fill("psi")
    toggle, text = form.locator("[data-test=editor-advanced]"), form.locator("[name=body]")
    toggle.click()
    text.fill('{"green": null, "red": 0.2}')
    assert json.loads(_preview_sent(session, form)) == {"green": None, "red": 0.2}
    toggle.click()
    form.locator("[data-field=red]").fill("0.3")  # the fields change their own value and keep the written null
    assert json.loads(_preview_sent(session, form)) == {"green": None, "red": 0.3}
    toggle.click()
    before = len(session.sent("/api/settings/preview"))
    text.fill('{"green": 1e999, "red": 0.2}')
    form.get_by_role("button", name="Preview").click()
    expect(form.locator("[data-test=error-body]")).to_have_text("the value is not valid JSON")
    assert len(session.sent("/api/settings/preview")) == before


@pytest.mark.parametrize("held", [True, False], ids=["a value in effect", "nothing in effect"])
def test_typing_the_id_keeps_the_typed_fields_and_the_json(session: Session, harness: Harness, *, held: bool) -> None:
    if held:
        _seed(harness, "model", "churn", ("limits", "psi", SCALED))
    form = _open(session, harness, "model/churn")
    form.locator("[name=kind]").select_option("limits")
    key, red = form.locator("[name=key]"), form.locator("[data-field=red]")
    red.fill("-0.4")
    key.press_sequentially("psi")
    expect(red).to_have_value("-0.4")
    expect(form.locator("[data-field=green]")).to_have_value("-0.1" if held else "")  # untouched: from the value
    assert json.loads(_preview_sent(session, form)) == ({**SCALED, "red": -0.4} if held else {"red": -0.4})

    form.locator("[name=kind]").select_option("persistence")
    form.locator("[name=kind]").select_option("limits")
    expect(red).to_have_value("")
    toggle, text = form.locator("[data-test=editor-advanced]"), form.locator("[name=body]")
    toggle.click()
    key.press_sequentially("p")  # a text nobody typed in follows the fields
    expect(text).to_have_value("{}")
    text.fill('{"green": 0.5}')
    key.press("End")
    key.press_sequentially("si")
    expect(text).to_have_value('{"green": 0.5}')
    toggle.click()  # for the fields: what was written stays over the value of the id
    expect(form.locator("[data-field=green]")).to_have_value("0.5")
    expect(red).to_have_value("-0.2" if held else "")
    key.fill("")
    key.press_sequentially("psi")
    assert json.loads(_preview_sent(session, form)) == ({**SCALED, "green": 0.5} if held else {"green": 0.5})


def test_what_was_left_as_the_form_filled_it_in_the_json_starts_from_the_new_id(
    session: Session, harness: Harness
) -> None:
    _seed(harness, "model", "churn", ("limits", "psi", {"green": 0.1, "red": 0.25}))
    _seed(harness, "model", "churn", ("limits", "ks", {"green": 0.3, "red": 0.4}))
    form = _open(session, harness, "model/churn")
    form.locator("[name=kind]").select_option("limits")
    form.locator("[name=key]").fill("psi")
    toggle, text = form.locator("[data-test=editor-advanced]"), form.locator("[name=body]")
    toggle.click()
    text.fill('{"green": 0.1, "red": 0.5}')  # only red was changed
    toggle.click()
    form.locator("[name=key]").fill("ks")
    assert json.loads(_preview_sent(session, form)) == {"green": 0.3, "red": 0.5}
