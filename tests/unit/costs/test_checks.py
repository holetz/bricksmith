"""The six FinOps rules over synthetic rows with hand-derived values, boundaries included."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from bricksmith.costs.checks import FAIL, INFO, OK, UNKNOWN, WARN, CheckReport, Rule, run_checks
from bricksmith.costs.config import CostsConfig

AS_OF = date(2026, 12, 10)  # the last complete day is 12-09; the judged days 12-07..12-09; the baseline 11-09..12-06


def row(day: date, attribution: str, cost: float | None, **extra: object) -> dict[str, Any]:
    kind = attribution.split(":", maxsplit=1)[0] if ":" in attribution else "none"
    base: dict[str, Any] = {
        "usage_date": day.isoformat(),
        "attribution": attribution,
        "resource_kind": kind,
        "usage_unit": "DBU",
        "quantity": cost,
        "list_cost": cost,
        "currency": "USD" if cost is not None else None,
        "priced": cost is not None,
        "sku_name": "JOBS",
    }
    return {**base, **extra}


def series(attribution: str, values: dict[date, float]) -> list[dict[str, Any]]:
    return [row(day, attribution, cost) for day, cost in values.items()]


def days(start: date, end: date) -> list[date]:
    return [start + timedelta(days=n) for n in range((end - start).days + 1)]


def rule(report: CheckReport, code: str) -> Rule:
    return next(r for r in report.rules if r.code == code)


def test_unattributed_share_equal_to_the_threshold_passes() -> None:
    rows = [row(date(2026, 12, 5), "job:a", 90.0), row(date(2026, 12, 5), "unattributed", 10.0)]
    found = rule(run_checks(rows, CostsConfig(), AS_OF), "FO001")
    assert found.state == OK
    assert found.value == "10.0% of 100 USD"


def test_unattributed_share_above_the_threshold_fails_with_the_value_and_the_threshold() -> None:
    rows = [row(date(2026, 12, 5), "job:a", 89.0), row(date(2026, 12, 5), "unattributed", 11.0)]
    found = rule(run_checks(rows, CostsConfig(), AS_OF), "FO001")
    assert found.state == FAIL
    assert found.findings[0].subject == "unattributed"
    assert found.findings[0].detail == "11 USD (11.0%) of the list cost is unattributed; threshold <= 10%"


def test_unattributed_threshold_is_an_option() -> None:
    rows = [row(date(2026, 12, 5), "job:a", 89.0), row(date(2026, 12, 5), "unattributed", 11.0)]
    config = CostsConfig(unattributed_max_share=0.2)
    assert rule(run_checks(rows, config, AS_OF), "FO001").state == OK


def flat(values: list[float]) -> list[dict[str, Any]]:
    """One row per day from 11-09 to 12-09 for job:a: the baseline days take ``values`` cyclically, the rest 0."""
    baseline = days(date(2026, 11, 9), date(2026, 12, 6))
    return [row(d, "job:a", values[i % len(values)]) for i, d in enumerate(baseline)]


def test_a_day_equal_to_the_anomaly_bound_passes() -> None:
    rows = [*flat([10.0]), *(row(d, "job:a", 10.0) for d in days(date(2026, 12, 7), date(2026, 12, 9)))]
    assert rule(run_checks(rows, CostsConfig(), AS_OF), "FO002").state == OK  # median 10, MAD 0, bound 10


def test_a_day_above_the_anomaly_bound_fails() -> None:
    rows = [*flat([10.0]), *(row(d, "job:a", 10.0) for d in days(date(2026, 12, 7), date(2026, 12, 8)))]
    rows.append(row(date(2026, 12, 9), "job:a", 11.0))
    found = rule(run_checks(rows, CostsConfig(), AS_OF), "FO002")
    assert found.state == FAIL
    assert [f.subject for f in found.findings] == ["job:a"]
    assert "2026-12-09 cost 11 USD is above the bound 10" in found.findings[0].detail


def test_the_bound_is_the_median_plus_k_scaled_mads() -> None:
    # 14 days of 10 and 14 of 12: median 11, every deviation 1, MAD 1, bound 11 + 4 * 1.4826 = 16.9304
    rows = flat([10.0, 12.0])
    inside = [*rows, *(row(d, "job:a", 16.93) for d in days(date(2026, 12, 7), date(2026, 12, 9)))]
    assert rule(run_checks(inside, CostsConfig(), AS_OF), "FO002").state == OK
    outside = [*rows, *(row(d, "job:a", 16.94) for d in days(date(2026, 12, 7), date(2026, 12, 9)))]
    found = rule(run_checks(outside, CostsConfig(), AS_OF), "FO002")
    assert found.state == FAIL
    assert len(found.findings) == 3


def test_a_spike_under_the_minimum_amount_is_not_anomalous() -> None:
    rows = [row(d, "job:a", 0.0) for d in days(date(2026, 11, 9), date(2026, 12, 6))]
    rows.append(row(date(2026, 12, 9), "job:a", 1.0))  # above the bound 0, not above min_amount 1
    assert rule(run_checks(rows, CostsConfig(), AS_OF), "FO002").state == OK


def test_the_incomplete_day_is_never_judged() -> None:
    rows = [*flat([10.0]), row(date(2026, 12, 10), "job:a", 500.0)]  # as_of itself is inside the billing lag
    assert rule(run_checks(rows, CostsConfig(), AS_OF), "FO002").state == OK


def test_too_little_history_is_unknown_never_ok() -> None:
    rows = [row(d, "job:a", 10.0) for d in days(date(2026, 12, 1), date(2026, 12, 9))]  # 9 days, min_days is 14
    found = rule(run_checks(rows, CostsConfig(), AS_OF), "FO002")
    assert found.state == UNKNOWN
    assert "9 day(s) of history, fewer than min_days 14: not enough history" in found.findings[0].detail


def test_waste_share_equal_to_the_threshold_passes_and_above_fails() -> None:
    jobs = [row(date(2026, 12, 5), "job:a", 100.0)]
    config = CostsConfig()
    equal = [row(date(2026, 12, 5), "job:a", 5.0)]
    assert rule(run_checks(jobs, config, AS_OF, wasted=equal), "FO003").state == OK
    above = [row(date(2026, 12, 5), "job:a", 6.0)]
    found = rule(run_checks(jobs, config, AS_OF, wasted=above), "FO003")
    assert found.state == FAIL
    assert found.findings[0].detail == "failed runs burned 6 USD, 6.0% of the job cost; threshold <= 5%"


def test_waste_without_wasted_rows_is_unknown_and_warehouse_spend_is_not_job_cost() -> None:
    rows = [row(date(2026, 12, 5), "warehouse:w", 100.0)]
    assert rule(run_checks(rows, CostsConfig(), AS_OF), "FO003").state == UNKNOWN
    wasted = [row(date(2026, 12, 5), "job:a", 1.0)]
    assert rule(run_checks(rows, CostsConfig(), AS_OF, wasted=wasted), "FO003").state == FAIL  # no job cost to carry it


def test_budget_over_fails_and_a_forecast_alone_warns() -> None:
    config = CostsConfig(budgets={"monthly_cost": 100.0})
    spent = [row(d, "job:a", 10.1) for d in days(date(2026, 12, 1), date(2026, 12, 10))]  # 101 in ten days
    over = rule(run_checks(spent, config, AS_OF), "FO004")
    assert over.state == FAIL
    assert over.findings[0].subject == "project"
    assert over.findings[0].detail.startswith("Month-to-date money (list price) 101 is over the budget of 100.")
    # 100 is not over the budget of 100, and its forecast is 310
    on_edge = [row(d, "job:a", 10.0) for d in days(date(2026, 12, 1), date(2026, 12, 10))]
    warned = rule(run_checks(on_edge, config, AS_OF), "FO004")
    assert warned.state == WARN
    assert warned.findings[0].status == WARN
    assert "forecast money (list price) 310 for 2026-12 exceeds the budget of 100" in warned.findings[0].detail


def test_a_budget_within_its_forecast_is_ok_and_one_per_attribution_is_judged_apart() -> None:
    config = CostsConfig(budgets={"monthly_cost": 1000.0, "job:a": 50.0})
    rows = [row(d, "job:a", 10.0) for d in days(date(2026, 12, 1), date(2026, 12, 10))]
    rows += [row(d, "job:b", 1.0) for d in days(date(2026, 12, 1), date(2026, 12, 10))]
    found = rule(run_checks(rows, config, AS_OF), "FO004")
    assert found.state == FAIL  # job:a spent 100 against 50; the project 110 against 1000 is fine
    assert [f.subject for f in found.findings] == ["job:a"]


def test_no_declared_budget_is_not_a_finding() -> None:
    rows = [row(date(2026, 12, 5), "job:a", 10.0)]
    found = rule(run_checks(rows, CostsConfig(), AS_OF), "FO004")
    assert (found.state, found.value, found.findings) == (OK, "no budget declared", ())


def test_unpriced_usage_fails_and_names_the_sku() -> None:
    rows = [row(date(2026, 12, 5), "job:a", 10.0), row(date(2026, 12, 5), "job:a", None, quantity=3.0, sku_name="NEW")]
    found = rule(run_checks(rows, CostsConfig(), AS_OF), "FO005")
    assert found.state == FAIL
    assert found.findings[0].subject == "NEW"
    assert "3 of usage has no list price" in found.findings[0].detail
    assert rule(run_checks(rows[:1], CostsConfig(), AS_OF), "FO005").state == OK


def test_priced_text_from_a_csv_file_is_read() -> None:
    rows = [row(date(2026, 12, 5), "job:a", 10.0, priced="False", quantity=2.0)]
    assert rule(run_checks(rows, CostsConfig(), AS_OF), "FO005").state == FAIL


def test_top_movers_list_the_largest_growth_first_and_never_fail() -> None:
    before = days(date(2026, 11, 26), date(2026, 12, 2))
    now = days(date(2026, 12, 3), date(2026, 12, 9))
    rows = [row(d, "job:a", 1.0) for d in before] + [row(d, "job:a", 3.0) for d in now]  # 7 -> 21: +14
    rows += [row(d, "job:b", 2.0) for d in before + now]  # flat: not a mover
    rows += [row(d, "job:c", 1.5) for d in now]  # 0 -> 10.5: +10.5
    report = run_checks(rows, CostsConfig(top=2), AS_OF)
    found = rule(report, "FO006")
    assert found.state == INFO
    assert [f.subject for f in found.findings] == ["job:a", "job:c"]
    assert found.findings[0].detail.endswith("cost 21 USD against 7 the week before (+14); top 2")
    assert all(f.status == INFO for f in found.findings)
    assert not any(r.state == FAIL for r in report.rules if r.code == "FO006")


def test_a_second_currency_is_reported_apart_and_never_added() -> None:
    rows = [row(date(2026, 12, 5), "job:a", 90.0), row(date(2026, 12, 5), "unattributed", 10.0)]
    rows.append(row(date(2026, 12, 5), "unattributed", 50.0, currency="EUR"))
    report = run_checks(rows, CostsConfig(), AS_OF)
    assert report.currency == "USD"
    assert report.other_currencies == {"EUR": 50.0}
    assert rule(report, "FO001").state == OK  # the EUR row is not in the 10% share
    assert "reported apart, never added: EUR 50" in report.to_text()


def test_no_rows_is_unknown_for_every_rule() -> None:
    report = run_checks([], CostsConfig(), AS_OF)
    assert [r.state for r in report.rules] == [UNKNOWN] * 6
    assert not report.failed


def test_the_report_serializes_every_rule_with_its_threshold() -> None:
    rows = [row(date(2026, 12, 5), "job:a", 89.0), row(date(2026, 12, 5), "unattributed", 11.0)]
    data = run_checks(rows, CostsConfig(), AS_OF).to_dict()
    assert data["failed"] is True
    assert [r["code"] for r in data["rules"]] == ["FO001", "FO002", "FO003", "FO004", "FO005", "FO006"]
    assert data["rules"][0]["threshold"] == "<= 10%"
    assert data["options"]["anomaly_k"] == 4.0


def test_a_partly_priced_row_counts_only_its_unpriced_quantity() -> None:
    rows = [row(date(2026, 12, 5), "job:a", 10.0, quantity=10.0, unpriced_quantity=4.0, priced=False)]
    found = rule(run_checks(rows, CostsConfig(), AS_OF), "FO005")
    assert found.state == FAIL
    assert found.value == "4 unpriced"
