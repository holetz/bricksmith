"""Monitoring parameters as data: write-time validation, relax or tighten, the fold, four eyes, diff and preview."""
# ruff: noqa: PT018 - dense assertions

from __future__ import annotations

from typing import Any

import pytest

from bricksmith.monitor.errors import MonitorError
from bricksmith.monitor.persistence import PersistencePolicy
from bricksmith.monitor.settings import (
    APPLIED,
    APPROVED,
    PROPOSED,
    REJECTED,
    RELAX,
    TIGHTEN,
    Change,
    SelfApprovalError,
    SupersededError,
    body_of,
    classify,
    decide,
    diff,
    effective,
    pending,
    preview,
    propose,
    setting_row,
    validate,
)

NOW = "2026-03-01T10:00:00+00:00"
LATER = "2026-03-02T10:00:00+00:00"
RULE = {"id": "amount-psi", "metric": "psi", "column": "amount", "limits": {"green": 0.2, "red": 0.4}}


def _row(kind: str, key: str, body: object, *, state: str = APPLIED, monitor: str = "stability", **extra: str) -> dict:
    fields = {"effective_from": "2026-03-01", "direction": TIGHTEN, "author": "ana", "reason": "r",
              "created_at": NOW} | extra  # fmt: skip
    return setting_row(monitor=monitor, entity="orders", kind=kind, key=key, body=body, state=state, **fields)


@pytest.mark.parametrize(
    ("monitor", "kind", "key", "body", "message"),
    [
        ("stability", "rule", "x", {"id": "x", "metric": "nope", "limits": {"green": 1, "red": 2}}, "unknown metric"),
        ("stability", "rule", "y", RULE, "whose id is the key"),
        ("model", "limits", "psi", {"green": 0.5, "red": 0.1}, "out of order"),
        ("model", "limits", "nope", {"green": 0.1, "red": 0.2}, "unknown metric"),
        ("model", "limits", "psi", {"green": 0.1, "red": 0.2, "kind": "relative", "reference": "out_of_time"},
         "declare that reference"),
        ("stability", "persistence", "", {"yellow": -1}, "cannot be negative"),
        ("model", "persistence", "", {"close_after": 0}, "close_after"),
        ("stability", "owner", "", {"criticality": "huge"}, "criticality must be one of"),
        ("stability", "notify", "", {"on": ["nope"]}, "notify on takes"),
        ("model", "owner", "", {"owner": "ana"}, "model settings take"),
        ("model", "notify", "", True, "model settings take"),
        ("other", "rule", "x", RULE, "monitor must be"),
        ("stability", "persistence", "k", {}, "takes no key"),
        ("stability", "rule", " ", RULE, "needs a key"),
    ],
)  # fmt: skip
def test_an_invalid_value_is_refused_with_the_run_parser_message(
    monitor: str, kind: str, key: str, body: object, message: str
) -> None:
    with pytest.raises(MonitorError, match=message):
        validate(monitor, kind, key, body)


def test_valid_values_of_every_kind_pass_and_a_null_rule_removes_it() -> None:
    assert validate("stability", "rule", "amount-psi", RULE) == RULE
    assert validate("model", "rule", "r", {"id": "r", "metric": "ks", "limits": {"green": 0.3, "red": 0.2,
                                                                                  "direction": "lower"}})  # fmt: skip
    assert validate("model", "limits", "psi", None) is None
    assert validate("stability", "rule", "amount-psi", None) is None
    assert validate("stability", "owner", "", {"owner": " ana ", "criticality": "high"}) == {
        "owner": "ana", "criticality": "high"}  # fmt: skip
    assert validate("stability", "notify", "", body=False) is False


def test_the_row_is_complete_hashed_and_refuses_a_missing_author_or_reason() -> None:
    row = _row("rule", "amount-psi", RULE)
    assert len(row["change_id"]) == 16 and body_of(row) == RULE and row["effective_from"] == "2026-03-01"
    assert row != _row("rule", "amount-psi", RULE, created_at=LATER)
    with pytest.raises(MonitorError, match="author and reason"):
        _row("rule", "amount-psi", RULE, author=" ")
    with pytest.raises(MonitorError, match="ISO date"):
        _row("rule", "amount-psi", RULE, effective_from="soon")


def _limits(green: float, red: float, direction: str = "higher") -> dict[str, Any]:
    return {"green": green, "red": red, "direction": direction}


@pytest.mark.parametrize(
    ("old", "new", "expected"),
    [
        (_limits(0.1, 0.25), _limits(0.1, 0.2), TIGHTEN),
        (_limits(0.1, 0.25), _limits(0.15, 0.25), RELAX),
        (_limits(0.1, 0.25), None, RELAX),
        (None, _limits(0.1, 0.25), TIGHTEN),
        (_limits(0.3, 0.2, "lower"), _limits(0.35, 0.25, "lower"), TIGHTEN),
        (_limits(0.3, 0.2, "lower"), _limits(0.3, 0.1, "lower"), RELAX),
        (_limits(0.1, 0.25), _limits(0.1, 0.25, "both"), RELAX),
    ],
)
def test_model_limits_classify_against_the_value_in_effect(old: object, new: object, expected: str) -> None:
    in_effect = _row("limits", "psi", old, monitor="model")
    assert classify("model", "limits", "psi", in_effect, new) == expected


def test_a_first_value_relaxes_since_nothing_proves_it_stricter() -> None:
    for kind, key, body in (("rule", "amount-psi", RULE), ("persistence", "", {"yellow": 1})):
        assert classify("stability", kind, key, None, body) == RELAX


def test_rules_persistence_owner_and_notify_classify() -> None:
    rule = _row("rule", "amount-psi", RULE)
    narrower = {**RULE, "limits": {"green": 0.1, "red": 0.3}}
    wider = {**RULE, "limits": {"green": 0.3, "red": 0.4}}
    assert classify("stability", "rule", "amount-psi", rule, narrower) == TIGHTEN
    assert classify("stability", "rule", "amount-psi", rule, wider) == RELAX
    assert classify("stability", "rule", "amount-psi", rule, None) == RELAX
    assert classify("stability", "rule", "amount-psi", rule, {**narrower, "segment": "north"}) == RELAX
    info = {"id": "i", "informational_segments": ["a", "b"]}
    held = _row("rule", "i", info)
    assert classify("stability", "rule", "i", held, {"id": "i", "informational_segments": ["a"]}) == TIGHTEN
    assert classify("stability", "rule", "i", held, {"id": "i", "informational_segments": ["a", "c"]}) == RELAX

    policy = _row("persistence", "", {"yellow": 3, "red": 2})
    assert classify("stability", "persistence", "", policy, {"yellow": 2, "red": 2}) == TIGHTEN
    assert classify("stability", "persistence", "", policy, {"yellow": 4, "red": 2}) == RELAX
    assert classify("stability", "persistence", "", policy, {"yellow": 0, "red": 2}) == RELAX
    assert classify("stability", "persistence", "", policy, {"yellow": 3, "red": 2, "close_after": 2}) == RELAX
    assert classify("stability", "persistence", "", policy, {"yellow": 3, "red": 2, "immediate_red": True}) == TIGHTEN

    owner = _row("owner", "", {"owner": "ana", "criticality": "high"})
    assert classify("stability", "owner", "", owner, {"owner": "bo", "criticality": "critical"}) == TIGHTEN
    assert classify("stability", "owner", "", owner, {"owner": "ana", "criticality": "low"}) == RELAX
    assert classify("stability", "owner", "", owner, {"owner": "", "criticality": "high"}) == RELAX

    notify = _row("notify", "", {"on": ["opened", "escalated"], "min_severity": "warning"})
    assert classify("stability", "notify", "", notify, body=True) == TIGHTEN
    assert classify("stability", "notify", "", notify, {"on": ["opened"]}) == RELAX
    assert classify("stability", "notify", "", notify, {"min_severity": "critical"}) == RELAX
    assert classify("stability", "notify", "", notify, body=False) == RELAX


def test_the_fold_takes_the_latest_applied_or_approved_row_in_effect() -> None:
    first = _row("persistence", "", {"yellow": 3})
    second = _row("persistence", "", {"yellow": 2}, created_at=LATER)
    future = _row("persistence", "", {"yellow": 1}, created_at="2026-03-03T00:00:00+00:00", effective_from="2026-04-01")
    proposed = _row("persistence", "", {"yellow": 9}, state=PROPOSED, created_at="2026-03-04T00:00:00+00:00")
    other = _row("persistence", "", {"yellow": 5}, monitor="model", created_at="2026-03-05T00:00:00+00:00")
    rows = [proposed, future, other, second, first]
    assert body_of(effective(rows, "stability", "orders", "2026-03-10")["persistence", ""]) == {"yellow": 2}
    assert body_of(effective(rows, "stability", "orders", "2026-04-01")["persistence", ""]) == {"yellow": 1}
    assert effective(rows, "stability", "orders", "2026-02-01") == {}
    assert body_of(effective(rows, "model", "orders", "2026-03-10")["persistence", ""]) == {"yellow": 5}


def test_a_tightening_change_applies_and_a_relaxing_one_is_proposed() -> None:
    rows = [_row("persistence", "", {"yellow": 3})]
    tighter = propose(rows, Change("stability", "orders", "persistence", "", {"yellow": 2}, "noise"), author="bo",
                      created_at=LATER)  # fmt: skip
    looser = propose(rows, Change("stability", "orders", "persistence", "", {"yellow": 5}, "noise"), author="bo",
                     created_at=LATER)  # fmt: skip
    assert (tighter["state"], tighter["direction"]) == (APPLIED, TIGHTEN)
    assert (looser["state"], looser["direction"]) == (PROPOSED, RELAX)
    assert looser["effective_from"] == "2026-03-02"
    with pytest.raises(MonitorError, match="in the past"):
        propose(rows, Change("stability", "orders", "persistence", "", {"yellow": 2}, "r", "2026-02-01"), author="bo",
                created_at=LATER)  # fmt: skip
    with pytest.raises(MonitorError, match="unknown metric"):
        propose(rows, Change("model", "m", "limits", "nope", None, "r"), author="bo", created_at=LATER)


def test_four_eyes_approve_once_by_somebody_else_and_never_a_superseded_proposal() -> None:
    held = _row("persistence", "", {"yellow": 3})
    proposal = propose([held], Change("stability", "orders", "persistence", "", {"yellow": 5}, "noisy"), author="bo",
                       created_at=LATER)  # fmt: skip
    rows = [held, proposal]
    assert [p["change_id"] for p in pending(rows)] == [proposal["change_id"]]
    with pytest.raises(SelfApprovalError):
        decide(rows, proposal["change_id"], approve=True, author="BO", reason="ok", created_at=LATER)
    approved = decide(rows, proposal["change_id"], approve=True, author="cy", reason="ok", created_at=LATER)
    assert approved["state"] == APPROVED and approved["refers_to"] == proposal["change_id"]
    assert body_of(approved) == {"yellow": 5} and approved["author"] == "cy"
    assert body_of(effective([*rows, approved], "stability", "orders", "2026-03-02")["persistence", ""]) == {
        "yellow": 5
    }
    assert pending([*rows, approved]) == []
    with pytest.raises(MonitorError, match="no pending proposal"):
        decide([*rows, approved], proposal["change_id"], approve=True, author="cy", reason="ok", created_at=LATER)

    rejected = decide(rows, proposal["change_id"], approve=False, author="bo", reason="no", created_at=LATER)
    assert rejected["state"] == REJECTED and effective([*rows, rejected], "stability", "orders", "2026-03-02")[
        "persistence", ""] == held  # fmt: skip

    newer = _row("persistence", "", {"yellow": 2}, created_at="2026-03-02T11:00:00+00:00")
    with pytest.raises(SupersededError) as raised:
        decide([*rows, newer], proposal["change_id"], approve=True, author="cy", reason="ok", created_at=LATER)
    assert raised.value.newer["change_id"] == newer["change_id"]


def test_the_diff_lists_the_changed_fields() -> None:
    assert diff({"yellow": 3, "red": 2}, {"yellow": 5, "red": 2}) == [{"field": "yellow", "before": 3, "after": 5}]
    assert diff(None, {"green": 1}) == [{"field": "green", "before": None, "after": 1}]
    changes = diff(RULE, {**RULE, "limits": {"green": 0.1, "red": 0.4}})
    assert changes == [{"field": "limits.green", "before": 0.2, "after": 0.1}]


def _series(*values: tuple[str, float, str]) -> list[dict[str, Any]]:
    return [{"period": p, "segment": "", "column": "amount", "metric": "psi", "value": v, "status": s,
             "period_date": f"{p}-01"} for p, v, s in values]  # fmt: skip


def test_the_preview_recolors_stored_values_and_reports_opened_and_closed_alerts() -> None:
    series = _series(("2026-01", 0.3, "yellow"), ("2026-02", 0.3, "yellow"), ("2026-03", 0.3, "yellow"))
    narrower = {**RULE, "limits": {"green": 0.1, "red": 0.25}}
    report = preview("stability", "orders", "rule", "amount-psi", old=RULE, new=narrower, series=series)
    assert [c["after"] for c in report["changes"]] == ["red", "red", "red"]
    assert report["opened"] == [] and report["closed"] == []  # yellow three times is already open; red keeps it
    wider = {**RULE, "limits": {"green": 0.5, "red": 0.6}}
    report = preview("stability", "orders", "rule", "amount-psi", old=RULE, new=wider, series=series)
    assert report["closed"] == [{"segment": "", "column": "amount", "metric": "psi"}]
    stricter = {"yellow": 4, "red": 2}
    report = preview("stability", "orders", "persistence", "", old=None, new=stricter, series=series)
    assert report["closed"] == [{"segment": "", "column": "amount", "metric": "psi"}] and report["changes"] == []
    assert (
        preview("stability", "orders", "owner", "", old=None, new={"owner": "a"}, series=series)["supported"] is False
    )


def test_the_preview_of_a_model_limit_uses_the_compared_value_and_a_disabled_judgment_closes() -> None:
    rows = [{"monitoring_period": p, "segment": "", "column": "", "metric": "psi", "value": 9.0, "compared_value": 0.3,
             "light": "red"} for p in ("2026-01", "2026-02")]  # fmt: skip
    report = preview("model", "m", "limits", "psi", old={"green": 0.1, "red": 0.25}, new=None, series=rows,
                     persistence=PersistencePolicy(red=2))  # fmt: skip
    assert report["closed"] == [{"segment": "", "column": "", "metric": "psi"}]
    assert [c["after"] for c in report["changes"]] == ["none", "none"]
    report = preview("model", "m", "limits", "psi", old={"green": 0.1, "red": 0.25}, new={"green": 0.5, "red": 0.6},
                     series=rows)  # fmt: skip
    assert [c["after"] for c in report["changes"]] == ["green", "green"]


def test_the_preview_counts_every_colour_it_changes_and_lists_the_first_ones() -> None:
    series = _series(*((f"p{n:03d}", 0.3, "yellow") for n in range(73)))
    narrower = {**RULE, "limits": {"green": 0.1, "red": 0.25}}
    report = preview("stability", "orders", "rule", "amount-psi", old=RULE, new=narrower, series=series)
    assert report["changed"] == 73
    assert [c["period"] for c in report["changes"]] == [f"p{n:03d}" for n in range(50)]
