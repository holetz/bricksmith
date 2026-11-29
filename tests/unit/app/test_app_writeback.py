"""The write-back rules: the acceptance window, ignore and snooze, versions and repeats, the pending overlay."""
# ruff: noqa: PT018 - dense assertions

from __future__ import annotations

import pytest

from bricksmith.app.guards import Refused
from bricksmith.app.writeback import Conflict, Policy, check, latest_run, overlay, translate
from bricksmith.errors import UsageError
from bricksmith.monitor.actions import action_row

TODAY = "2026-02-01T10:00:00+00:00"
POLICY = Policy()


def _refused(data: dict[str, str], policy: Policy = POLICY) -> str:
    with pytest.raises(Refused) as caught:
        translate(data, policy, TODAY)
    assert caught.value.status == 400
    return caught.value.message


def test_ignore_is_a_bounded_risk_acceptance_with_a_mandatory_end_date() -> None:
    by_days = translate({"action": "ignore", "reason": "known", "days": "7"}, POLICY, TODAY)
    assert by_days == {"action": "risk_accepted", "reason": "known", "valid_until": "2026-02-08"}
    by_date = translate({"action": "ignore", "reason": "known", "valid_until": "2026-05-02"}, POLICY, TODAY)
    assert by_date["valid_until"] == "2026-05-02" and by_date["action"] == "risk_accepted"
    assert "end date" in _refused({"action": "ignore", "reason": "known"})
    assert "at most 90 days" in _refused({"action": "ignore", "reason": "r", "valid_until": "2026-05-03"})
    assert "before today" in _refused({"action": "ignore", "reason": "r", "valid_until": "2026-01-31"})
    assert "not both" in _refused({"action": "ignore", "reason": "r", "days": "1", "valid_until": "2026-02-02"})
    assert "whole number" in _refused({"action": "ignore", "reason": "r", "days": "-1"})
    assert "ISO date" in _refused({"action": "ignore", "reason": "r", "valid_until": "soon"})


def test_a_plain_acceptance_obeys_the_project_window() -> None:
    tight = Policy(ignore_days=3, ignore_max_days=14)
    assert "at most 14 days" in _refused({"action": "risk_accepted", "reason": "r", "days": "15"}, tight)
    ok = translate({"action": "risk_accepted", "reason": "r", "days": "14"}, tight, TODAY)
    assert ok["valid_until"] == "2026-02-15"
    assert tight.payload(TODAY) == {
        "today": "2026-02-01", "ignore_days": 3, "ignore_max_days": 14, "snooze_max_days": 3,
        "ignore_until": "2026-02-04",
    }  # fmt: skip


def test_snooze_is_a_short_acceptance_labelled_in_its_reason() -> None:
    row = translate({"action": "snooze", "reason": "waiting for the load", "days": "3"}, POLICY, TODAY)
    assert row == {"action": "risk_accepted", "reason": "snooze: waiting for the load", "valid_until": "2026-02-04"}
    again = translate({"action": "snooze", "reason": "snooze: already", "days": "1"}, POLICY, TODAY)
    assert again["reason"] == "snooze: already"
    assert "a snooze ends at most 3 days" in _refused({"action": "snooze", "reason": "r", "days": "4"})


def test_other_actions_pass_through_and_take_no_days() -> None:
    closed = {"action": "closed", "reason": "r", "resolution": "fixed"}
    assert translate(closed, POLICY, TODAY) == closed
    assert "takes no days" in _refused({"action": "analysis", "reason": "r", "days": "2"})


def test_the_policy_refuses_an_unbounded_or_inverted_window() -> None:
    for bad in ({"ignore_max_days": 91}, {"ignore_max_days": 0}, {"ignore_days": 30, "ignore_max_days": 10},
                {"snooze_max_days": 0}):  # fmt: skip
        with pytest.raises(UsageError):
            Policy(**bad)


def _row(action: str = "analysis", reason: str = "r", created_at: str = TODAY, valid_until: str = "") -> dict:
    return action_row(
        entity="model", name="churn", alert_id="a1", action=action, reason=reason, author="ana",
        created_at=created_at, valid_until=valid_until,
    )  # fmt: skip


def test_a_repeat_is_not_written_and_a_stale_version_is_refused_with_the_newer_row() -> None:
    latest = _row()
    wanted = {"action": "analysis", "reason": "r", "author": "ana"}
    assert check(latest, {**wanted, "valid_until": None}, latest["action_id"]) is True
    assert check(latest, wanted, "stale") is True  # a retried click repeats the latest: one row whatever it saw
    assert check(latest, {**wanted, "reason": "other"}, latest["action_id"]) is False
    assert check(None, wanted, "") is False
    assert check(latest, {**wanted, "reason": "other"}, None) is False  # no version sent: no check
    with pytest.raises(Conflict) as caught:
        check(latest, {**wanted, "reason": "other"}, "")
    assert caught.value.status == 409 and caught.value.newer == latest
    with pytest.raises(Conflict):
        check(None, wanted, "someone-elses")


def test_the_latest_finished_run() -> None:
    runs = [{"finished_at": "2026-01-02T00:00:00Z"}, {"finished_at": None}, {"finished_at": "2026-01-03T00:00:00Z"}]
    assert latest_run(runs) == "2026-01-03T00:00:00Z"
    assert latest_run([{"finished_at": ""}]) == ""


def test_the_overlay_shows_unfolded_decisions_as_pending() -> None:
    alerts = [
        {"model": "churn", "alert_id": "a1", "state": "open", "action": None},
        {"model": "churn", "alert_id": "a2", "state": "open", "action": "analysis"},
        {"model": "churn", "alert_id": "a3", "state": "open", "action": None},
    ]
    before = {**_row(created_at="2026-01-01T00:00:00Z"), "alert_id": "a2", "action_id": "old"}
    after = _row("risk_accepted", created_at=TODAY, valid_until="2026-02-05")
    runs = [{"model": "churn", "finished_at": "2026-01-15T00:00:00Z"}, {"model": "other", "finished_at": TODAY}]
    rows = {r["alert_id"]: r for r in overlay(alerts, [before, after], runs, "model", TODAY)}
    assert rows["a1"]["pending"] is True and rows["a1"]["effective_state"] == "accepted"
    assert rows["a1"]["seen"] == after["action_id"] and rows["a1"]["valid_until"] == "2026-02-05"
    assert rows["a1"]["state"] == "open"  # the stored state stays as the run left it
    assert rows["a2"]["pending"] is False and rows["a2"]["seen"] == "old" and "effective_state" not in rows["a2"]
    assert rows["a3"] == {**alerts[2], "seen": "", "pending": False}
    unrun = overlay(alerts[1:2], [before], [], "model", TODAY)[0]
    assert unrun["pending"] is True and unrun["effective_state"] == "open"  # no finished run: nothing folded yet


def test_the_overlay_folds_a_stability_closure_with_its_resolution() -> None:
    closed = action_row(
        entity="dataset", name="orders", alert_id="s1", action="closed", reason="r", author="ana", created_at=TODAY,
        resolution="fixed", resolutions=("fixed",),
    )  # fmt: skip
    alert = {"dataset": "orders", "alert_id": "s1", "effective_state": "open", "action": None}
    row = overlay([alert], [closed], [], "dataset", TODAY)[0]
    assert row["effective_state"] == "closed" and row["resolution"] == "fixed" and row["pending"] is True
