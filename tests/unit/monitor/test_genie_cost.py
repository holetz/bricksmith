"""Genie spend against budgets on synthetic usage rows: cost per answer and one alert per breached budget."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.errors import ValidationError
from bricksmith.monitor import genie_cost as gc

if TYPE_CHECKING:
    from pathlib import Path


def cost(day: str, agent: str, list_cost: float | None, *, complete: bool = True) -> dict[str, Any]:
    return {"usage_date": day, "space_id": agent, "list_cost": list_cost, "complete": complete}


def message(day: str, agent: str, *, failed: bool = False) -> dict[str, Any]:
    return {"created_date": day, "space_id": agent, "failed": failed}


ROWS = [
    cost("2026-03-01", "spaceA", 30.0),
    cost("2026-03-02", "spaceA", 50.0, complete=False),
    cost("2026-03-01", "spaceB", None),
    cost("2026-02-28", "spaceA", 999.0),
]
MESSAGES = [
    message("2026-03-01", "spaceA"),
    message("2026-03-01", "spaceA"),
    message("2026-03-01", "spaceA", failed=True),
    message("2026-03-02", "spaceA"),
    message("2026-03-01", "spaceB"),
]


def value(report: gc.GenieCostReport, metric: str, agent: str) -> float | None:
    return next(m.value for m in report.measurements if m.metric == metric and m.subject == agent)


def test_daily_rows_give_cost_per_answered_message() -> None:
    daily = gc.daily_rows(ROWS, MESSAGES, month="2026-03")
    found = {(row["agent"], row["day"]): row for row in daily}
    assert set(found) == {("spaceA", "2026-03-01"), ("spaceA", "2026-03-02"), ("spaceB", "2026-03-01")}
    assert found["spaceA", "2026-03-01"]["answered"] == 2
    assert found["spaceA", "2026-03-01"]["cost_per_answer"] == pytest.approx(15.0)
    assert found["spaceA", "2026-03-02"]["complete"] is False
    assert found["spaceB", "2026-03-01"]["cost_per_answer"] is None


def test_month_to_date_spend_counts_incomplete_days_and_names_the_last_complete_one() -> None:
    report = gc.monitor_genie_cost(ROWS, MESSAGES, month="2026-03")
    assert value(report, gc.SPEND, "spaceA") == pytest.approx(80.0)
    assert value(report, gc.ANSWERED, "spaceA") == 3
    assert value(report, gc.COST_PER_ANSWER, "spaceA") == pytest.approx(80.0 / 3)
    spend = next(m for m in report.measurements if m.metric == gc.SPEND and m.subject == "spaceA")
    assert spend.detail["complete_through"] == "2026-03-01"
    assert report.alerts == ()


def test_a_budget_breach_raises_one_alert() -> None:
    budgets = gc.budgets_from([{"agent": "spaceA", "monthly": 70}, {"agent": "spaceB", "monthly": 10}])
    report = gc.monitor_genie_cost(ROWS, MESSAGES, budgets, month="2026-03", run_id="r1")
    assert value(report, gc.BUDGET_USED, "spaceA") == pytest.approx(80.0 / 70)
    assert len(report.alerts) == 1
    alert = report.alerts[0]
    assert alert.kind == gc.KIND
    assert alert.severity == "critical"
    assert alert.subject == "spaceA:genie_budget:2026-03:1"
    assert alert.details["threshold"] == 1.0
    assert alert.run_id == "r1"
    assert "ALERT [critical]" in report.to_text()


def test_a_warning_threshold_alerts_below_the_whole_budget() -> None:
    budgets = (gc.GenieBudget("spaceA", 95.0, thresholds=(1.0, 0.5, 0.8)),)
    report = gc.monitor_genie_cost(ROWS, MESSAGES, budgets, month="2026-03")
    assert [(a.severity, a.details["threshold"]) for a in report.alerts] == [("warning", 0.8)]


def test_an_agent_with_a_budget_and_no_rows_is_measured_at_zero() -> None:
    report = gc.monitor_genie_cost([], [], (gc.GenieBudget("spaceZ", 5.0),), month="2026-03")
    assert value(report, gc.BUDGET_USED, "spaceZ") == 0.0
    assert value(report, gc.COST_PER_ANSWER, "spaceZ") is None
    assert report.alerts == ()


@pytest.mark.parametrize(
    ("items", "message"),
    [
        ([{"agent": "", "monthly": 1}], "needs an agent"),
        ([{"agent": "a", "monthly": 0}], "monthly must be a positive number"),
        ([{"agent": "a", "monthly": True}], "monthly must be a positive number"),
        ([{"agent": "a", "monthly": 1, "thresholds": []}], "thresholds must be positive"),
        ([{"agent": "a", "monthly": 1, "thresholds": [-0.1]}], "thresholds must be positive"),
        ([{"agent": "a", "monthly": 1}, {"agent": "a", "monthly": 2}], "declared twice: a"),
    ],
)
def test_bad_budgets_are_refused(items: list[dict[str, Any]], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        gc.budgets_from(items)


def test_the_month_must_be_a_calendar_month() -> None:
    with pytest.raises(ValidationError, match="month must be YYYY-MM"):
        gc.monitor_genie_cost([], month="March")


@pytest.mark.parametrize("null_cost", [None, ""])
def test_an_attributed_row_with_no_cost_keeps_the_days_estimate(null_cost: object) -> None:
    rows = [
        {**cost("2026-03-01", "spaceA", 10.0), "method": "estimate", "identity_type": "user"},
        {**cost("2026-03-01", "spaceA", None), "list_cost": null_cost, "method": "attributed", "identity_type": ""},
    ]
    (day,) = gc.daily_rows(rows, [], month="2026-03")
    assert day["list_cost"] == pytest.approx(10.0)
    assert day["complete"] is True


def test_an_agent_day_with_estimate_and_attributed_rows_counts_once_with_attributed_winning() -> None:
    rows = [
        {**cost("2026-03-01", "spaceA", 10.0), "method": "estimate", "identity_type": "user"},
        {**cost("2026-03-01", "spaceA", 10.0), "method": "attributed", "identity_type": ""},
        {**cost("2026-03-02", "spaceA", 4.0), "method": "estimate", "identity_type": "user"},
        {**cost("2026-03-02", "spaceA", 6.0), "method": "estimate", "identity_type": "service_principal"},
    ]
    budgets = [gc.GenieBudget("spaceA", 15.0)]
    report = gc.monitor_genie_cost(rows, [], budgets, month="2026-03")
    assert value(report, gc.SPEND, "spaceA") == pytest.approx(20.0)  # 10 attributed + (4 + 6) estimate days
    only_double = gc.monitor_genie_cost(rows[:2], [], budgets, month="2026-03")
    assert value(only_double, gc.SPEND, "spaceA") == pytest.approx(10.0)
    assert value(only_double, gc.BUDGET_USED, "spaceA") == pytest.approx(10.0 / 15.0)
    assert only_double.alerts == ()


@pytest.mark.parametrize(
    "unused",
    [
        {"usage_date": "2026-02-10", "space_id": "spaceA"},  # another month
        {"usage_date": "2026-03-01", "space_id": ""},  # no agent
        {"usage_date": "not-a-day", "space_id": "spaceA"},  # unreadable day
    ],
)
def test_a_malformed_cost_on_a_row_the_monitor_does_not_use_is_skipped(unused: dict[str, Any]) -> None:
    rows = [
        {**cost("2026-03-01", "spaceA", 10.0), "method": "estimate", "identity_type": "user"},
        {**unused, "list_cost": "n/a", "method": "attributed", "identity_type": ""},
    ]
    (day,) = gc.daily_rows(rows, [], month="2026-03")
    assert day["list_cost"] == pytest.approx(10.0)


def test_a_malformed_cost_on_a_used_row_still_raises() -> None:
    rows = [{**cost("2026-03-01", "spaceA", None), "list_cost": "n/a", "method": "attributed"}]
    with pytest.raises(ValueError, match="n/a"):
        gc.daily_rows(rows, [], month="2026-03")


def test_the_project_file_declares_budgets_by_agent_key(tmp_path: Path) -> None:
    (tmp_path / "bricksmith.toml").write_text(
        "[genie.budgets.sales]\nmonthly = 500\nthresholds = [0.5, 1.0]\n[genie.budgets.ops]\nmonthly = 20.5\n",
        encoding="utf-8",
    )
    found = {budget.agent: budget for budget in gc.load_budgets(tmp_path)}
    assert found["sales"] == gc.GenieBudget("sales", 500, (0.5, 1.0))
    assert found["ops"].thresholds == gc.DEFAULT_THRESHOLDS


def test_no_budget_table_declares_none(tmp_path: Path) -> None:
    assert gc.load_budgets(tmp_path) == ()
    (tmp_path / "bricksmith.toml").write_text("[genie]\n", encoding="utf-8")
    assert gc.load_budgets(tmp_path) == ()


@pytest.mark.parametrize(
    ("toml", "message"),
    [
        ("[genie.budgets.a]\nthresholds = [1]\n", "monthly budget"),
        ("[genie.budgets.a]\nmonthly = 5\nweekly = 1\n", "unknown keys weekly"),
        ("[genie.budgets.a]\nmonthly = -5\n", "monthly must be a positive number"),
        ("[genie.budgets.a]\nmonthly = 5\nthresholds = 1\n", "thresholds must be a list"),
        ("[genie]\nbudgets = 3\n", "must be tables"),
    ],
)
def test_a_bad_budget_table_is_refused(tmp_path: Path, toml: str, message: str) -> None:
    (tmp_path / "bricksmith.toml").write_text(toml, encoding="utf-8")
    with pytest.raises(ValidationError, match=message):
        gc.load_budgets(tmp_path)
