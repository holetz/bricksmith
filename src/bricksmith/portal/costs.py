"""The cost source of the portal: DBU spend and list-price money of the project's jobs from the billing system tables.

:class:`CostSource` reads, through one SQL warehouse (:class:`bricksmith.monitor.stability.sql.SqlRunner`: Statement
Execution, named parameters only), ``system.billing.usage`` joined to ``system.billing.list_prices``,
``system.lakeflow.jobs`` and ``system.lakeflow.job_run_timeline``. Every statement is filtered to the project's job ids,
which travel as numbered named parameters (``:j0``, ``:j1``, ...) in an ``IN`` list whose length is fixed by the
caller's list, never built from values; with no job nothing is read. One :meth:`CostSource.overview` answers the
spend per day and per job, the failed runs with what they burned, the monthly budget state of ``[ops.budgets]``
(:func:`budget_state`: month-to-date, linear forecast and burn-down) and the warehouse cost of the portal's own reads.

Money is the list price (``pricing.default`` times the DBU) in the currency of the price table: a different currency is
reported apart and never added, a usage row with no list price counts its DBU and is reported as unpriced. Billing lags
the run by hours, so the latest figures can grow. :class:`SystemTablesUsageProvider` is the
:class:`bricksmith.ops.report.UsageProvider` over the same reads: a task's DBU is the spend of the project's job named
like the task.
"""

from __future__ import annotations

import calendar
import threading
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    from bricksmith.monitor.stability.sql import SqlRunner
    from bricksmith.ops.budgets import Budgets

#: The window of the daily series, in days, and its bounds.
DEFAULT_DAYS = 30
MAX_DAYS = 92
#: A run that ended in one of these result states wasted what it spent.
FAILED_RESULTS = ("FAILED", "ERROR", "TIMED_OUT")
SOURCE = "Databricks billing system tables"
UNIT = "DBU"
_TOP = 20
_WASTED = 50

_PRICED = """FROM system.billing.usage u
LEFT JOIN system.billing.list_prices p
  ON u.sku_name = p.sku_name AND u.cloud = p.cloud AND u.usage_start_time >= p.price_start_time
  AND (p.price_end_time IS NULL OR u.usage_start_time < p.price_end_time)
  AND (p.price_end_time IS NULL OR p.price_end_time > CAST(:since AS TIMESTAMP))"""
_MONEY = "SUM(CASE WHEN p.pricing.default IS NULL THEN 0 ELSE u.usage_quantity * p.pricing.default END)"
_UNPRICED = "SUM(CASE WHEN p.pricing.default IS NULL THEN u.usage_quantity ELSE 0 END)"


def _marks(count: int) -> tuple[str, list[str]]:
    """Return the ``IN`` list text and the parameter names for ``count`` job ids."""
    names = [f"j{i}" for i in range(count)]
    return ", ".join(f":{n}" for n in names), names


def daily_sql(count: int) -> str:
    """Return the statement of the spend per day, per job and per currency for ``count`` jobs."""
    marks, _ = _marks(count)
    return (
        f"SELECT CAST(u.usage_date AS STRING) AS day, u.usage_metadata.job_id AS job_id, p.currency_code AS currency, "
        f"SUM(u.usage_quantity) AS dbus, {_MONEY} AS cost, {_UNPRICED} AS unpriced_dbus {_PRICED} "
        f"WHERE u.usage_unit = 'DBU' AND u.usage_date >= CAST(:since AS DATE) AND u.usage_metadata.job_id IN ({marks}) "
        "GROUP BY CAST(u.usage_date AS STRING), u.usage_metadata.job_id, p.currency_code"
    )


def names_sql(count: int) -> str:
    """Return the statement of the latest name of each of ``count`` jobs."""
    marks, _ = _marks(count)
    return (
        "SELECT job_id, MAX_BY(name, change_time) AS name FROM system.lakeflow.jobs "  # noqa: S608
        f"WHERE job_id IN ({marks}) GROUP BY job_id"
    )


def wasted_sql(count: int) -> str:
    """Return the statement of the failed runs since a date and the usage each one burned, for ``count`` jobs."""
    marks, _ = _marks(count)
    failed = ", ".join(f"'{r}'" for r in FAILED_RESULTS)
    return (
        "WITH runs AS (SELECT job_id, run_id, MIN(period_start_time) AS started, "  # noqa: S608
        "MAX_BY(result_state, period_end_time) AS result FROM system.lakeflow.job_run_timeline "
        f"WHERE period_start_time >= CAST(:since AS TIMESTAMP) AND job_id IN ({marks}) GROUP BY job_id, run_id), "
        f"spend AS (SELECT u.usage_metadata.job_run_id AS run_id, p.currency_code AS currency, "
        f"SUM(u.usage_quantity) AS dbus, {_MONEY} AS cost {_PRICED} "
        f"WHERE u.usage_unit = 'DBU' AND u.usage_date >= CAST(:since AS DATE) AND u.usage_metadata.job_id IN ({marks}) "
        "GROUP BY u.usage_metadata.job_run_id, p.currency_code) "
        "SELECT r.job_id AS job_id, r.run_id AS run_id, CAST(r.started AS STRING) AS started, r.result AS result, "
        "s.currency AS currency, COALESCE(s.dbus, 0) AS dbus, COALESCE(s.cost, 0) AS cost "
        f"FROM runs r LEFT JOIN spend s ON r.run_id = s.run_id WHERE r.result IN ({failed}) "
        f"ORDER BY r.started DESC LIMIT {_WASTED}"
    )


WAREHOUSE_SQL = (
    f"SELECT p.currency_code AS currency, SUM(u.usage_quantity) AS dbus, {_MONEY} AS cost {_PRICED} "
    "WHERE u.usage_unit = 'DBU' AND u.usage_date >= CAST(:since AS DATE) "
    "AND u.usage_metadata.warehouse_id = :warehouse "
    "GROUP BY p.currency_code"
)


def _num(value: object) -> float:
    """Return a SQL value (a string, a number or nothing) as a float, ``0.0`` for nothing."""
    try:
        return float(value) if value is not None else 0.0  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0.0


def _round(value: float) -> float:
    return round(value, 4)


def budget_state(daily: Mapping[str, tuple[float, float]], budgets: Budgets, today: date) -> dict[str, Any]:
    """Evaluate the declared monthly limits against ``daily`` (day text → DBU, money) for the month of ``today``.

    Month-to-date is the sum of the days from the first of the month; the forecast is month-to-date over the elapsed
    days (today counts) times the days in the month. A limit is ``over`` when month-to-date exceeds it, ``forecast``
    when only the forecast does, else ``ok``; the burn-down is the limit minus the cumulative spend per day, with the
    forecast line from today to the month's end. The overall state is the heaviest of the declared limits, ``none``
    when no limit is declared.
    """
    first = today.replace(day=1)
    length = calendar.monthrange(today.year, today.month)[1]
    elapsed = today.day
    month = {d: v for d, v in daily.items() if first.isoformat() <= d <= today.isoformat()}
    limits = {"dbus": budgets.max_monthly_dbus, "cost": budgets.max_monthly_cost}
    found: dict[str, Any] = {
        "month": first.strftime("%Y-%m"),
        "elapsed_days": elapsed,
        "days_in_month": length,
        "limits": {},
        "burn": {},
        "alerts": [],
        "state": "none",
    }
    rank = {"none": 0, "ok": 1, "forecast": 2, "over": 3}
    for index, (name, limit) in enumerate(limits.items()):
        if limit is None:
            continue
        per_day = {d: v[index] for d, v in month.items()}
        spent = sum(per_day.values())
        forecast = spent / elapsed * length
        state = "over" if spent > limit else "forecast" if forecast > limit else "ok"
        label = "DBU" if name == "dbus" else "money (list price)"
        found["limits"][name] = {
            "limit": limit,
            "month_to_date": _round(spent),
            "forecast": _round(forecast),
            "state": state,
            "used_percent": _round(spent / limit * 100),
        }
        if state == "over":
            found["alerts"].append(f"Month-to-date {label} {_round(spent):g} is over the budget of {limit:g}.")
        elif state == "forecast":
            found["alerts"].append(
                f"The forecast {label} {_round(forecast):g} for {found['month']} exceeds the budget of {limit:g}."
            )
        cumulative, series = 0.0, []
        for number in range(1, length + 1):
            day = first.replace(day=number)
            cumulative += per_day.get(day.isoformat(), 0.0)
            actual = _round(limit - cumulative) if number <= elapsed else None
            projected = _round(limit - spent - spent / elapsed * (number - elapsed)) if number >= elapsed else None
            series.append({"day": day.isoformat(), "actual": actual, "projected": projected})
        found["burn"][name] = series
        if rank[state] > rank[found["state"]]:
            found["state"] = state
    return found


class CostSource:
    """Read the project's jobs' spend through one warehouse; ``statements`` counts the statements issued."""

    def __init__(
        self,
        runner: SqlRunner,
        *,
        warehouse: str,
        budgets: Budgets,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        """Bind the runner, the warehouse whose own cost is shown, the declared budgets and the clock."""
        self.runner, self.warehouse, self.budgets = runner, warehouse, budgets
        self._now = now or (lambda: datetime.now(UTC))
        self.statements = 0
        self._lock = threading.Lock()

    def _run(self, statement: str, params: Mapping[str, object]) -> list[dict[str, Any]]:
        with self._lock:
            self.statements += 1
        return self.runner.run(statement, params)

    def overview(self, job_ids: Sequence[int], days: int = DEFAULT_DAYS) -> dict[str, Any]:
        """Return the spend over the last ``days`` days and the month's budget for ``job_ids``."""
        days = max(1, min(int(days), MAX_DAYS))
        today = self._now().astimezone(UTC).date()
        window = today - timedelta(days=days - 1)
        base: dict[str, Any] = {
            "source": SOURCE,
            "unit": UNIT,
            "days": days,
            "since": window.isoformat(),
            "today": today.isoformat(),
            "generated": self._now().astimezone(UTC).isoformat(timespec="seconds"),
            "jobs": len(job_ids),
            "warehouse": self.warehouse,
        }
        if not job_ids:
            return {**base, **_empty(), "statements": [], "portal_reads": self._reads(None)}
        ids = [str(i) for i in job_ids]
        _, names = _marks(len(ids))
        params = dict(zip(names, ids, strict=True))
        fetch_from = min(window, today.replace(day=1))
        rows = self._run(daily_sql(len(ids)), {**params, "since": fetch_from.isoformat()})
        titles = {str(r["job_id"]): str(r["name"]) for r in self._run(names_sql(len(ids)), params)}
        failed = self._run(wasted_sql(len(ids)), {**params, "since": window.isoformat()})
        currency = _main_currency(rows)
        daily = _daily(rows, currency)
        in_window = [r for r in rows if str(r["day"]) >= window.isoformat()]
        reads = self._reads(self._run(WAREHOUSE_SQL, {"since": window.isoformat(), "warehouse": self.warehouse}))
        by_job = _by_job(in_window, failed, titles, currency)
        wasted = _wasted(failed, titles, currency)
        spent_dbus, spent_cost = sum(j["dbus"] for j in by_job), sum(j["cost"] for j in by_job)
        wasted_dbus, wasted_cost = sum(w["dbus"] for w in wasted), sum(w["cost"] for w in wasted)
        other = _other_currencies(in_window, currency)
        return {
            **base,
            "currency": currency,
            "other_currencies": other,
            "priced": not any(_num(r["unpriced_dbus"]) for r in in_window),
            "unpriced_dbus": _round(sum(_num(r["unpriced_dbus"]) for r in in_window)),
            "totals": {
                "dbus": _round(spent_dbus),
                "cost": _round(spent_cost),
                "failed_runs": len(wasted),
                "wasted_dbus": _round(wasted_dbus),
                "wasted_cost": _round(wasted_cost),
                "wasted_percent": _round(wasted_cost / spent_cost * 100) if spent_cost else 0.0,
            },
            "daily": [
                {"day": d, "dbus": _round(v[0]), "cost": _round(v[1])}
                for d, v in sorted(daily.items())
                if d >= window.isoformat()
            ],
            "by_job": by_job[:_TOP],
            "wasted": wasted,
            "budget": budget_state(daily, self.budgets, today),
            "statements": [
                {"name": "daily", "sql": daily_sql(len(ids))},
                {"name": "jobs", "sql": names_sql(len(ids))},
                {"name": "wasted", "sql": wasted_sql(len(ids))},
                {"name": "warehouse", "sql": WAREHOUSE_SQL},
            ],
            "portal_reads": reads,
        }

    def _reads(self, rows: list[dict[str, Any]] | None) -> dict[str, Any]:
        """Return the cost of the portal's own reads: statements issued here, and the warehouse's own spend."""
        found = rows or []
        return {
            "statements": self.statements,
            "warehouse": self.warehouse,
            "warehouse_dbus": _round(sum(_num(r["dbus"]) for r in found)),
            "warehouse_cost": _round(sum(_num(r["cost"]) for r in found)),
            "warehouse_currency": next((str(r["currency"]) for r in found if r.get("currency")), ""),
            "note": "The warehouse figure covers every user of that warehouse in the window; "
            "the statement count is this portal process only.",
        }


def _empty() -> dict[str, Any]:
    return {
        "currency": "",
        "other_currencies": {},
        "priced": True,
        "unpriced_dbus": 0.0,
        "totals": {
            "dbus": 0.0,
            "cost": 0.0,
            "failed_runs": 0,
            "wasted_dbus": 0.0,
            "wasted_cost": 0.0,
            "wasted_percent": 0.0,
        },
        "daily": [],
        "by_job": [],
        "wasted": [],
        "budget": {"state": "none", "limits": {}, "alerts": [], "burn": {}},
    }


def _main_currency(rows: Sequence[Mapping[str, Any]]) -> str:
    """Return the currency carrying the most money (the first seen on a tie); ``""`` when none is priced."""
    money: dict[str, float] = defaultdict(float)
    for row in rows:
        if row.get("currency"):
            money[str(row["currency"])] += _num(row["cost"])
    return max(money, key=lambda c: money[c], default="")


def _in(row: Mapping[str, Any], currency: str) -> bool:
    """Tell whether a row's money is in ``currency`` (an unpriced row has no currency and no money)."""
    return not row.get("currency") or str(row["currency"]) == currency


def _daily(rows: Sequence[Mapping[str, Any]], currency: str) -> dict[str, tuple[float, float]]:
    found: dict[str, list[float]] = defaultdict(lambda: [0.0, 0.0])
    for row in rows:
        found[str(row["day"])][0] += _num(row["dbus"])
        if _in(row, currency):
            found[str(row["day"])][1] += _num(row["cost"])
    return {d: (v[0], v[1]) for d, v in found.items()}


def _other_currencies(rows: Sequence[Mapping[str, Any]], currency: str) -> dict[str, float]:
    other: dict[str, float] = defaultdict(float)
    for row in rows:
        if row.get("currency") and str(row["currency"]) != currency:
            other[str(row["currency"])] += _num(row["cost"])
    return {c: _round(v) for c, v in sorted(other.items())}


def _by_job(
    rows: Sequence[Mapping[str, Any]], failed: Sequence[Mapping[str, Any]], titles: Mapping[str, str], currency: str
) -> list[dict[str, Any]]:
    found: dict[str, dict[str, Any]] = {}
    for row in rows:
        job = str(row["job_id"])
        entry = found.setdefault(
            job,
            {
                "job_id": job,
                "name": titles.get(job, job),
                "dbus": 0.0,
                "cost": 0.0,
                "wasted_dbus": 0.0,
                "wasted_cost": 0.0,
            },
        )
        entry["dbus"] += _num(row["dbus"])
        entry["cost"] += _num(row["cost"]) if _in(row, currency) else 0.0
    for row in failed:
        entry = found.get(str(row["job_id"]))
        if entry is not None:
            entry["wasted_dbus"] += _num(row["dbus"])
            entry["wasted_cost"] += _num(row["cost"]) if _in(row, currency) else 0.0
    ordered = sorted(found.values(), key=lambda e: (-e["cost"], -e["dbus"], e["name"].lower()))
    by_money = any(e["cost"] for e in ordered)  # the share is of money when any is priced, else of DBU
    total = sum(e["cost" if by_money else "dbus"] for e in ordered)
    for entry in ordered:
        entry["share_percent"] = _round(entry["cost" if by_money else "dbus"] / total * 100) if total else 0.0
        for key in ("dbus", "cost", "wasted_dbus", "wasted_cost"):
            entry[key] = _round(entry[key])
    return ordered


def _wasted(failed: Sequence[Mapping[str, Any]], titles: Mapping[str, str], currency: str) -> list[dict[str, Any]]:
    return [
        {
            "job_id": str(r["job_id"]),
            "job_name": titles.get(str(r["job_id"]), str(r["job_id"])),
            "run_id": str(r["run_id"]),
            "started": str(r["started"]),
            "result": str(r["result"]),
            "dbus": _round(_num(r["dbus"])),
            "cost": _round(_num(r["cost"])) if _in(r, currency) else 0.0,
        }
        for r in failed
    ]


class SystemTablesUsageProvider:
    """A :class:`bricksmith.ops.report.UsageProvider` over the billing system tables.

    ``usage(task_id)`` returns the DBU the project's job named ``task_id`` spent in the window, or ``None`` when no
    such job is in the project or it has no usage. ``jobs`` lists the project's ``(job_id, name)`` pairs; the answer
    is read once and kept for ``cache_seconds``.
    """

    def __init__(
        self,
        source: CostSource,
        jobs: Callable[[], Sequence[tuple[int, str]]],
        *,
        days: int = DEFAULT_DAYS,
        cache_seconds: int = 300,
    ) -> None:
        """Bind the source, the job list, the window and how long one read is reused."""
        self.source, self.jobs, self.days, self.cache_seconds = source, jobs, days, cache_seconds
        self._found: tuple[datetime, dict[str, float]] | None = None
        self._lock = threading.Lock()

    def _spend(self) -> dict[str, float]:
        with self._lock:
            now = self.source._now()  # noqa: SLF001 - the provider and its source share one clock
            if self._found and (now - self._found[0]).total_seconds() < self.cache_seconds:
                return self._found[1]
            listed = list(self.jobs())
            names = {str(job_id): name for job_id, name in listed}
            read = self.source.overview([job_id for job_id, _ in listed], self.days)
            spend = {str(names.get(j["job_id"], j["name"])): float(j["dbus"]) for j in read["by_job"]}
            self._found = (now, spend)
            return spend

    def usage(self, task_id: str) -> Mapping[str, Any] | None:
        """Return ``{"value", "unit", "source"}`` for the job named ``task_id``, or ``None`` when none is reported."""
        value = self._spend().get(task_id)
        if not value:
            return None
        return {"value": value, "unit": UNIT, "source": "system.billing.usage"}


__all__ = [
    "DEFAULT_DAYS",
    "FAILED_RESULTS",
    "MAX_DAYS",
    "SOURCE",
    "UNIT",
    "WAREHOUSE_SQL",
    "CostSource",
    "SystemTablesUsageProvider",
    "budget_state",
    "daily_sql",
    "names_sql",
    "wasted_sql",
]
