"""The cost source over fake SQL results: aggregation, money, wasted runs, the budget forecast and named parameters."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.ops.budgets import Budgets
from bricksmith.portal.costs import (
    WAREHOUSE_SQL,
    CostSource,
    SystemTablesUsageProvider,
    budget_state,
    daily_sql,
    names_sql,
    wasted_sql,
)

if TYPE_CHECKING:
    from bricksmith.ops.report import UsageProvider

NOW = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)


class FakeSql:
    """A runner that answers by the statement it is given and keeps every call."""

    def __init__(self, daily: list[dict[str, Any]], failed: list[dict[str, Any]] | None = None) -> None:
        self.daily = daily
        self.failed = failed or []
        self.calls: list[tuple[str, dict[str, object]]] = []
        self.warehouse = [{"currency": "USD", "dbus": "2.5", "cost": "1.75"}]

    def run(self, statement: str, params: dict[str, object] | None = None) -> list[dict[str, Any]]:
        self.calls.append((statement, dict(params or {})))
        if "system.lakeflow.job_run_timeline" in statement:
            return self.failed
        if "system.lakeflow.jobs" in statement:
            return [{"job_id": "11", "name": "load_orders"}, {"job_id": "22", "name": "build_marts"}]
        if "warehouse_id = :warehouse" in statement:
            return self.warehouse
        return self.daily


def row(  # noqa: PLR0913, PLR0917 - one column each
    day: str, job: str, dbus: str, cost: str, currency: str | None = "USD", unpriced: str = "0"
) -> dict[str, Any]:
    return {"day": day, "job_id": job, "currency": currency, "dbus": dbus, "cost": cost, "unpriced_dbus": unpriced}


DAILY = [
    row("2026-12-01", "11", "10", "7"),
    row("2026-12-01", "22", "5", "3.5"),
    row("2026-12-09", "11", "20", "14"),
    row("2026-12-10", "22", "15", "10.5"),
    row("2026-11-20", "11", "4", "2.8"),
]
FAILED = [
    {"job_id": "11", "run_id": "900", "started": "2026-12-09 01:00:00", "result": "FAILED", "currency": "USD",
     "dbus": "6", "cost": "4.2"},
    {"job_id": "22", "run_id": "901", "started": "2026-12-08 01:00:00", "result": "TIMED_OUT", "currency": None,
     "dbus": "0", "cost": "0"},
]  # fmt: skip


def source(daily: list[dict[str, Any]] | None = None, budgets: Budgets | None = None) -> tuple[CostSource, FakeSql]:
    fake = FakeSql(DAILY if daily is None else daily, FAILED)
    return CostSource(fake, warehouse="wh1", budgets=budgets or Budgets(), now=lambda: NOW), fake  # type: ignore[arg-type]


def test_the_overview_adds_spend_per_day_per_job_and_the_wasted_runs() -> None:
    cost, _ = source()
    found = cost.overview([11, 22], days=30)
    assert found["currency"] == "USD"
    assert found["unit"] == "DBU"
    assert found["totals"]["dbus"] == 54
    assert found["totals"]["cost"] == 37.8
    assert [d["day"] for d in found["daily"]] == ["2026-11-20", "2026-12-01", "2026-12-09", "2026-12-10"]
    assert [(j["name"], j["dbus"], j["cost"]) for j in found["by_job"]] == [
        ("load_orders", 34.0, 23.8), ("build_marts", 20.0, 14.0)
    ]  # fmt: skip
    assert found["by_job"][0]["share_percent"] == 62.963
    assert found["by_job"][0]["wasted_cost"] == 4.2
    assert found["by_job"][1]["wasted_cost"] == 0.0
    assert [w["run_id"] for w in found["wasted"]] == ["900", "901"]
    assert found["totals"]["failed_runs"] == 2
    assert found["totals"]["wasted_cost"] == 4.2
    assert found["totals"]["wasted_percent"] == 11.1111
    assert found["priced"] is True


def test_only_a_list_of_more_than_fifty_failed_runs_is_capped() -> None:
    one = {**FAILED[0], "run_id": "1"}
    full = [{**one, "run_id": str(n)} for n in range(51)]
    for failed, capped in ((full, True), (full[:-1], False)):
        cost = CostSource(FakeSql(DAILY, failed), warehouse="wh1", budgets=Budgets(), now=lambda: NOW)  # type: ignore[arg-type]
        found = cost.overview([11], days=30)
        assert (found["wasted_capped"], found["totals"]["failed_runs"]) == (capped, 50)


def test_the_month_is_billed_only_when_it_has_usage_rows() -> None:
    cost, _ = source()
    assert cost.overview([11], days=30)["month_billed"] is True
    cost, _ = source(daily=[row("2026-11-20", "11", "1", "1")])
    assert cost.overview([11], days=30)["month_billed"] is False


def test_money_left_out_keeps_a_money_budget_from_being_within_its_limit() -> None:
    budgets = Budgets(max_monthly_dbus=10_000, max_monthly_cost=10_000)
    for extra in (row("2026-12-09", "11", "4", "0", None, "4"), row("2026-12-09", "11", "4", "3", "EUR")):
        cost, _ = source([*DAILY, extra], budgets)
        budget = cost.overview([11], days=30)["budget"]
        assert {n: x["state"] for n, x in budget["limits"].items()} == {"dbus": "ok", "cost": "partial"}
        assert budget["state"] == "partial"


def test_the_window_trims_the_series_but_not_the_month() -> None:
    cost, fake = source()
    found = cost.overview([11], days=3)
    assert [d["day"] for d in found["daily"]] == ["2026-12-09", "2026-12-10"]
    assert fake.calls[0][1]["since"] == "2026-12-01"  # the month starts before the 3-day window
    assert cost.overview([11], days=500)["days"] == 92


def test_no_value_reaches_the_statement_text_and_every_read_is_scoped_to_the_jobs() -> None:
    cost, fake = source()
    cost.overview([11, 22], days=30)
    for statement, params in fake.calls:
        assert ":since" in statement or ":warehouse" in statement or "job_id IN (:j0, :j1)" in statement
        for value in params.values():
            assert str(value) not in statement
    scoped = [call for call in fake.calls if "job_id IN" in call[0]]
    assert len(scoped) == 3
    for statement, params in scoped:
        assert "IN (:j0, :j1)" in statement
        assert params["j0"] == "11"
        assert params["j1"] == "22"
    assert fake.calls[-1][1] == {"since": "2026-11-11", "warehouse": "wh1"}


def test_the_text_of_each_statement_depends_only_on_the_job_count() -> None:
    assert daily_sql(3).count(":j") == 3
    assert names_sql(1).count(":j") == 1
    assert wasted_sql(2).count(":j") == 4
    assert "'; DROP" not in daily_sql(2)


def test_every_priced_statement_ignores_prices_that_ended_before_the_window() -> None:
    priced = [daily_sql(1), wasted_sql(1), WAREHOUSE_SQL]
    for statement in priced:
        assert "p.price_end_time > CAST(:since AS TIMESTAMP)" in statement
        assert ":since" in statement


def test_no_job_reads_nothing_and_says_so() -> None:
    cost, fake = source()
    found = cost.overview([], days=30)
    assert fake.calls == []
    assert found["totals"]["dbus"] == 0
    assert found["by_job"] == []
    assert found["jobs"] == 0


def test_a_second_currency_is_reported_apart_and_never_added() -> None:
    cost, _ = source([row("2026-12-09", "11", "10", "7"), row("2026-12-09", "22", "4", "300", "BRL")])
    found = cost.overview([11, 22], days=30)
    assert found["currency"] == "BRL"
    assert found["other_currencies"] == {"USD": 7.0}
    assert found["totals"]["cost"] == 300.0
    assert found["totals"]["dbus"] == 14.0


def test_unpriced_usage_counts_its_dbu_and_is_flagged() -> None:
    cost, _ = source([row("2026-12-09", "11", "10", "0", None, unpriced="10")])
    found = cost.overview([11], days=30)
    assert found["priced"] is False
    assert found["unpriced_dbus"] == 10.0
    assert found["currency"] == ""
    assert found["by_job"][0]["share_percent"] == 100.0


def test_the_cost_of_the_portals_own_reads_is_counted_and_shown() -> None:
    cost, _ = source()
    found = cost.overview([11], days=30)
    reads = found["portal_reads"]
    assert reads["statements"] == 4
    assert reads["warehouse"] == "wh1"
    assert (reads["warehouse_dbus"], reads["warehouse_cost"], reads["warehouse_currency"]) == (2.5, 1.75, "USD")
    assert "every user" in reads["note"]
    assert cost.overview([11], days=30)["portal_reads"]["statements"] == 8
    assert [s["name"] for s in found["statements"]] == ["daily", "jobs", "wasted", "warehouse"]


DAYS = {f"2026-12-{d:02d}": (10.0, 5.0) for d in range(1, 11)}


def test_the_forecast_is_linear_over_the_elapsed_days() -> None:
    found = budget_state(DAYS, Budgets(max_monthly_dbus=400, max_monthly_cost=100), date(2026, 12, 10))
    dbus, cost = found["limits"]["dbus"], found["limits"]["cost"]
    assert (dbus["month_to_date"], dbus["forecast"], dbus["state"]) == (100.0, 310.0, "ok")
    assert (cost["month_to_date"], cost["forecast"], cost["state"]) == (50.0, 155.0, "forecast")
    assert found["state"] == "forecast"
    assert len(found["alerts"]) == 1
    assert "exceeds the budget" in found["alerts"][0]
    series = found["burn"]["dbus"]
    assert len(series) == 31
    assert series[0] == {"day": "2026-12-01", "actual": 390.0, "projected": None}
    assert series[9] == {"day": "2026-12-10", "actual": 300.0, "projected": 300.0}
    assert series[30] == {"day": "2026-12-31", "actual": None, "projected": 90.0}


def test_over_budget_wins_and_no_budget_is_none() -> None:
    over = budget_state(DAYS, Budgets(max_monthly_dbus=90), date(2026, 12, 10))
    assert over["state"] == "over"
    assert "over the budget" in over["alerts"][0]
    assert over["limits"]["dbus"]["used_percent"] == pytest.approx(111.1111)
    none = budget_state(DAYS, Budgets(), date(2026, 12, 10))
    assert none["state"] == "none"
    assert none["limits"] == {}
    assert none["alerts"] == []


def test_the_budget_ignores_last_months_days() -> None:
    days = {**DAYS, "2026-11-30": (999.0, 999.0)}
    found = budget_state(days, Budgets(max_monthly_dbus=1000), date(2026, 12, 10))
    assert found["limits"]["dbus"]["month_to_date"] == 100.0


def test_the_overview_carries_the_budget_of_the_declared_limits() -> None:
    cost, _ = source(budgets=Budgets(max_monthly_cost=30))
    found = cost.overview([11, 22], days=30)
    assert found["budget"]["state"] == "over"
    assert found["budget"]["limits"]["cost"]["month_to_date"] == 35.0


def test_the_provider_reports_a_tasks_dbu_from_the_job_with_its_name_and_caches() -> None:
    cost, fake = source()
    provider = SystemTablesUsageProvider(cost, lambda: [(11, "load_orders"), (22, "build_marts")])
    assert provider.usage("load_orders") == {"value": 34.0, "unit": "DBU", "source": "system.billing.usage"}
    assert provider.usage("build_marts")["value"] == 20.0  # type: ignore[index]
    assert provider.usage("unknown_task") is None
    assert len(fake.calls) == 4  # one overview served all three answers


def _many(priced: int, unpriced: int) -> list[dict[str, Any]]:
    """Usage of ``priced`` jobs (100 up, the lowest id the costliest) and ``unpriced`` jobs (500 up, the same)."""
    return [row("2026-12-09", str(100 + n), "1", str(100 - n)) for n in range(priced)] + [
        row("2026-12-09", str(500 + n), str(100 - n), "0", None, str(100 - n)) for n in range(unpriced)
    ]


@pytest.mark.parametrize(
    ("priced", "unpriced", "shown_priced", "shown_unpriced", "left_out"),
    [
        (30, 0, 20, 0, 0),
        (3, 5, 3, 5, 0),
        (20, 1, 20, 1, 0),
        (4, 23, 4, 10, 13),
        (30, 25, 20, 10, 15),
        (0, 11, 0, 10, 1),
    ],
)
def test_an_unpriced_job_is_listed_after_the_priced_ones_and_never_cut_in_silence(
    priced: int, unpriced: int, shown_priced: int, shown_unpriced: int, left_out: int
) -> None:
    cost, _ = source(_many(priced, unpriced))
    found = cost.overview(range(100, 600), days=30)
    listed = [j["job_id"] for j in found["by_job"]]
    assert listed == [str(100 + n) for n in range(shown_priced)] + [str(500 + n) for n in range(shown_unpriced)]
    assert found["unlisted_unpriced"] == left_out
    assert found["jobs_with_usage"] == priced + unpriced
    assert len(found["usage"]) == priced + unpriced


def test_a_job_priced_only_in_another_currency_is_not_cut_in_silence() -> None:
    cost, _ = source([*_many(20, 0), row("2026-12-09", "900", "1", "1", "EUR")])
    found = cost.overview(range(100, 901), days=30)
    assert [j["job_id"] for j in found["by_job"]] == [*(str(100 + n) for n in range(20)), "900"]


def test_the_provider_reports_the_usage_of_a_job_the_list_leaves_out() -> None:
    cost, _ = source(_many(25, 0))
    provider = SystemTablesUsageProvider(cost, lambda: [(100 + n, f"task_{n}") for n in range(25)])
    assert provider.usage("task_24") == {"value": 1.0, "unit": "DBU", "source": "system.billing.usage"}


def test_the_provider_reports_nothing_for_a_job_without_usage() -> None:
    cost, _ = source([])
    provider = SystemTablesUsageProvider(cost, lambda: [(11, "load_orders")])
    assert provider.usage("load_orders") is None


def test_the_provider_adds_up_the_jobs_of_one_name_and_says_how_many() -> None:
    odd = "load 'orders' `x`; DROP\n%s é"
    cost, _ = source([row("2026-12-09", "11", "20", "14"), row("2026-12-09", "22", "15.5", "10")])
    provider = SystemTablesUsageProvider(cost, lambda: [(11, odd), (22, odd), (33, odd), (44, "alone")])
    assert provider.usage(odd) == {"value": 35.5, "unit": "DBU", "source": "system.billing.usage", "jobs": 3}
    assert provider.usage("alone") is None


def test_the_provider_keeps_a_job_with_no_name_under_its_number() -> None:
    cost, _ = source([row("2026-12-09", "11", "2", "1"), row("2026-12-09", "22", "3", "1")])
    provider = SystemTablesUsageProvider(cost, lambda: [(11, ""), (22, "")])
    assert provider.usage("11") == {"value": 2.0, "unit": "DBU", "source": "system.billing.usage"}
    assert provider.usage("22") == {"value": 3.0, "unit": "DBU", "source": "system.billing.usage"}
    assert provider.usage("") is None


@pytest.mark.parametrize("failing", ["system.billing.usage", "system.lakeflow.jobs", "job_run_timeline"])
def test_the_provider_raises_when_a_read_fails_also_after_a_good_one(failing: str) -> None:
    clock = [NOW]
    fake = FakeSql(DAILY, FAILED)
    cost = CostSource(fake, warehouse="wh1", budgets=Budgets(), now=lambda: clock[0])  # type: ignore[arg-type]
    provider = SystemTablesUsageProvider(cost, lambda: [(11, "load_orders")], cache_seconds=60)
    assert provider.usage("load_orders") is not None
    answer = fake.run

    def run(statement: str, params: dict[str, object] | None = None) -> list[dict[str, Any]]:
        if failing in statement:
            msg = "the warehouse did not answer"
            raise RuntimeError(msg)
        return answer(statement, params)

    fake.run = run  # type: ignore[method-assign]
    clock[0] += timedelta(seconds=61)
    for _ in range(2):
        with pytest.raises(RuntimeError):
            provider.usage("load_orders")


def test_the_provider_satisfies_the_usage_protocol() -> None:
    cost, _ = source()
    provider: UsageProvider = SystemTablesUsageProvider(cost, list)
    assert provider.usage("x") is None


def test_each_job_names_the_currencies_its_usage_is_priced_in() -> None:
    cost, _ = source(
        daily=[*DAILY, row("2026-12-09", "33", "8", "0", None, "8"), row("2026-12-09", "22", "1", "1", "EUR")]
    )
    found = {j["job_id"]: j["currencies"] for j in cost.overview([11, 22, 33], days=30)["by_job"]}
    assert found == {"11": ["USD"], "22": ["USD", "EUR"], "33": []}


def _failed(run: str, currency: str | None, dbus: str, cost: str) -> dict[str, Any]:
    return {"job_id": "11", "run_id": run, "started": "2026-12-09 01:00:00", "result": "FAILED",
            "currency": currency, "dbus": dbus, "cost": cost}  # fmt: skip


def test_the_warehouse_cost_never_adds_two_currencies_and_counts_what_has_no_price() -> None:
    cost, fake = source()
    fake.warehouse = [
        {"currency": "USD", "dbus": "2", "cost": "10", "unpriced_dbus": "0"},
        {"currency": "BRL", "dbus": "5", "cost": "50", "unpriced_dbus": "0"},
        {"currency": None, "dbus": "3", "cost": None, "unpriced_dbus": "3"},
    ]
    reads = cost.overview([11], days=30)["portal_reads"]
    assert (reads["warehouse_cost"], reads["warehouse_currency"], reads["warehouse_price"]) == (50.0, "BRL", "part")
    assert reads["warehouse_other"] == {"USD": 10.0}
    assert reads["warehouse_unpriced_dbus"] == 3.0
    assert reads["statements"] == 4


def test_a_warehouse_without_a_price_is_not_a_cost_of_zero() -> None:
    cost, fake = source()
    fake.warehouse = [{"currency": None, "dbus": "3", "cost": None, "unpriced_dbus": "3"}]
    reads = cost.overview([11], days=30)["portal_reads"]
    assert reads["warehouse_price"] == "none"


def test_a_failed_run_priced_in_two_currencies_is_one_run() -> None:
    cost, fake = source([row("2026-12-09", "11", "20", "14"), row("2026-12-09", "11", "1", "1", "EUR")])
    fake.failed = [_failed("900", "USD", "6", "4.2"), _failed("900", "EUR", "1", "1")]
    found = cost.overview([11], days=30)
    [run] = found["wasted"]
    assert (run["dbus"], run["cost"], run["price"], run["currencies"]) == (7.0, 4.2, "part", ["USD", "EUR"])
    assert found["totals"]["failed_runs"] == 1
    assert found["totals"]["wasted_cost"] == 4.2


def test_the_limit_of_failed_runs_counts_runs() -> None:
    cost, fake = source()
    fake.failed = [_failed(str(n), c, "1", "1") for n in range(30) for c in ("USD", "EUR")]
    found = cost.overview([11], days=30)
    assert (found["totals"]["failed_runs"], found["wasted_capped"]) == (30, False)
    statement = wasted_sql(1)
    assert statement.index("LIMIT 51") < statement.index("spend AS")
    assert statement.count("LIMIT") == 1


def test_each_day_and_job_says_how_much_of_its_usage_has_a_price() -> None:
    cost, _ = source([
        row("2026-12-07", "11", "4", "2"),
        row("2026-12-08", "22", "8", "0", None, "8"),
        row("2026-12-09", "33", "1", "1"),
        row("2026-12-09", "33", "3", "0", None, "3"),
        row("2026-12-10", "44", "1", "1", "EUR"),
    ])  # fmt: skip
    found = cost.overview([11, 22, 33, 44], days=30)
    assert [d["price"] for d in found["daily"]] == ["full", "none", "part", "none"]
    assert [d["currencies"] for d in found["daily"]] == [["USD"], [], ["USD"], ["EUR"]]
    assert {j["job_id"]: j["price"] for j in found["by_job"]} == {
        "11": "full",
        "22": "none",
        "33": "part",
        "44": "none",
    }


def test_a_month_with_no_price_leaves_the_money_budget_unmeasured() -> None:
    days = [row("2026-11-30", "11", "4", "2"), row("2026-12-09", "11", "8", "0", None, "8")]
    cost, _ = source(days, Budgets(max_monthly_cost=30))
    assert cost.overview([11], days=30)["money_measured"] is False
