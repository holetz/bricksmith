"""The cost source of the portal: DBU spend and list-price money of the project's jobs from the billing system tables.

:class:`CostSource` reads, through one SQL warehouse (:class:`bricksmith.monitor.stability.sql.SqlRunner`: Statement
Execution, named parameters only), ``system.billing.usage`` joined to ``system.billing.list_prices``,
``system.lakeflow.jobs`` and ``system.lakeflow.job_run_timeline``. Every statement is filtered to the project's job ids,
which travel as numbered named parameters (``:j0``, ``:j1``, ...) in an ``IN`` list whose length is fixed by the
caller's list, never built from values; with no job nothing is read. One :meth:`CostSource.overview` answers the
spend per day and per job, the failed runs with what they burned, the monthly budget state of ``[ops.budgets]``
(:func:`budget_state`: month-to-date, linear forecast and burn-down) and the warehouse cost of the portal's own reads.

Money is the list price (``pricing.default`` times the DBU) in the currency of the price table: a different currency is
reported apart and never added, a usage row with no list price counts its DBU and is reported as unpriced. Every money
figure carries how much of its usage it covers (:func:`price_of`). Billing lags the run by hours, so the latest figures
can grow. :class:`SystemTablesUsageProvider` is the :class:`bricksmith.ops.report.UsageProvider` over the same reads: a
task's DBU is the spend of the project's jobs named like the task, added up.
"""

from __future__ import annotations

import threading
from collections import Counter, defaultdict
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from bricksmith.billing import tables
from bricksmith.billing.pricing import priced_usage
from bricksmith.costs.checks import budget_state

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
_TOP_UNPRICED = 10
_WASTED = 50

_PRICE = priced_usage(since_param="since")
_PRICED = _PRICE.from_clause
_MONEY = _PRICE.money
_UNPRICED = _PRICE.unpriced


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
        f"SELECT job_id, MAX_BY(name, change_time) AS name FROM {tables.JOBS} "  # noqa: S608
        f"WHERE job_id IN ({marks}) GROUP BY job_id"
    )


def wasted_sql(count: int) -> str:
    """Return the statement of the failed runs since a date and the usage each one burned, for ``count`` jobs.

    The limit is on the runs, before the spend is joined: a run billed in two currencies comes as two rows.
    """
    marks, _ = _marks(count)
    failed = ", ".join(f"'{r}'" for r in FAILED_RESULTS)
    return (
        "WITH runs AS (SELECT job_id, run_id, MIN(period_start_time) AS started, "  # noqa: S608
        f"MAX_BY(result_state, period_end_time) AS result FROM {tables.JOB_RUN_TIMELINE} "
        f"WHERE period_start_time >= CAST(:since AS TIMESTAMP) AND job_id IN ({marks}) GROUP BY job_id, run_id), "
        f"failed AS (SELECT job_id, run_id, started, result FROM runs WHERE result IN ({failed}) "
        f"ORDER BY started DESC, run_id LIMIT {_WASTED + 1}), "  # one more tells a full list from a cut one
        f"spend AS (SELECT u.usage_metadata.job_run_id AS run_id, p.currency_code AS currency, "
        f"SUM(u.usage_quantity) AS dbus, {_MONEY} AS cost, {_UNPRICED} AS unpriced_dbus {_PRICED} "
        f"WHERE u.usage_unit = 'DBU' AND u.usage_date >= CAST(:since AS DATE) AND u.usage_metadata.job_id IN ({marks}) "
        "GROUP BY u.usage_metadata.job_run_id, p.currency_code) "
        "SELECT r.job_id AS job_id, r.run_id AS run_id, CAST(r.started AS STRING) AS started, r.result AS result, "
        "s.currency AS currency, COALESCE(s.dbus, 0) AS dbus, COALESCE(s.cost, 0) AS cost, "
        "COALESCE(s.unpriced_dbus, 0) AS unpriced_dbus "
        "FROM failed r LEFT JOIN spend s ON r.run_id = s.run_id ORDER BY r.started DESC, r.run_id"
    )


WAREHOUSE_SQL = (
    f"SELECT p.currency_code AS currency, SUM(u.usage_quantity) AS dbus, {_MONEY} AS cost, "
    f"{_UNPRICED} AS unpriced_dbus {_PRICED} "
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


def _unpriced(row: Mapping[str, Any]) -> float:
    """Return the DBU of a usage row with no list price: the whole of a row that has no currency."""
    return _num(row.get("unpriced_dbus")) or (0.0 if row.get("currency") else _num(row.get("dbus")))


def price_of(rows: Sequence[Mapping[str, Any]], currency: str) -> dict[str, Any]:
    """Return the money of usage ``rows`` in ``currency`` and how much of them it covers: the one rule for all money.

    ``price`` is ``full``, ``part`` (usage with no list price or in another currency is left out, so ``cost`` is a
    floor) or ``none`` (nothing is priced in ``currency``, so ``cost`` is no figure). ``currencies`` are those priced.
    """
    priced = [r for r in rows if r.get("currency") and (not _unpriced(r) or _unpriced(r) < _num(r.get("dbus")))]
    currencies = list(dict.fromkeys(str(r["currency"]) for r in priced))  # in the order first seen
    if currency not in currencies:
        price = "none"
    else:
        price = "part" if len(currencies) > 1 or any(_unpriced(r) for r in rows) else "full"
    cost = sum(_num(r.get("cost")) for r in rows if currency and str(r.get("currency") or "") == currency)
    return {"cost": _round(cost), "price": price, "currencies": currencies}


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

    def overview(self, job_ids: Sequence[int], days: int = DEFAULT_DAYS, *, capped: bool = False) -> dict[str, Any]:
        """Return the spend over the last ``days`` days and the month's budget for ``job_ids``.

        ``capped`` says ``job_ids`` are only part of the project's jobs, so no budget can be read as within its limit.
        """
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
        runs = _runs(failed)
        wasted_capped, runs = len(runs) > _WASTED, runs[:_WASTED]
        failed = [row for run in runs for row in run]
        currency = _main_currency(rows)
        daily = _daily(rows, currency)
        in_window = [r for r in rows if str(r["day"]) >= window.isoformat()]
        reads = self._reads(self._run(WAREHOUSE_SQL, {"since": window.isoformat(), "warehouse": self.warehouse}))
        by_job = _by_job(in_window, failed, titles, currency)
        wasted = _wasted(runs, titles, currency)
        spent_dbus = sum(j["dbus"] for j in by_job)
        spent, burned = price_of(in_window, currency), price_of([r for r in failed if _num(r["dbus"])], currency)
        spent_cost, wasted_cost = spent["cost"], burned["cost"]
        wasted_dbus = sum(w["dbus"] for w in wasted)
        other = _other_currencies(in_window, currency)
        listed = _listed(by_job)
        month = [r for r in rows if str(r["day"]) >= today.replace(day=1).isoformat()]
        # a month with usage and none of it priced in the currency has no money spent to compare with a budget
        month_price = price_of(month, currency)["price"]
        measured = bool(currency) and (not month or month_price != "none")
        return {
            **base,
            "currency": currency,
            "other_currencies": other,
            "priced": not any(_num(r["unpriced_dbus"]) for r in in_window),
            "unpriced_dbus": _round(sum(_num(r["unpriced_dbus"]) for r in in_window)),
            "totals": {
                "dbus": _round(spent_dbus),
                "cost": spent_cost,
                "price": spent["price"],
                "currencies": spent["currencies"],
                "failed_runs": len(wasted),
                "wasted_dbus": _round(wasted_dbus),
                "wasted_cost": wasted_cost,
                "wasted_price": burned["price"],
                "wasted_currencies": burned["currencies"],
                "wasted_percent": _round(wasted_cost / spent_cost * 100) if spent_cost else 0.0,
            },
            "wasted_capped": wasted_capped,
            "month_billed": bool(month),
            "money_measured": measured,
            "month_price": month_price,
            "jobs_with_usage": len(by_job),
            "daily": [
                {"day": d, "dbus": _round(v[0]), **price_of([r for r in in_window if str(r["day"]) == d], currency)}
                for d, v in sorted(daily.items())
                if d >= window.isoformat()
            ],
            "by_job": listed,
            "unlisted_unpriced": sum(j["price"] == "none" for j in by_job) - sum(j["price"] == "none" for j in listed),
            # every job read, not only the listed ones: the usage of a job never comes from the cut list
            "usage": {j["job_id"]: j["dbus"] for j in by_job},
            "wasted": wasted,
            "budget": budget_state(daily, self.budgets, today, partial=_partial(month, currency, capped=capped)),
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
        currency = _main_currency(found)
        money = price_of(found, currency)
        return {
            "statements": self.statements,
            "warehouse": self.warehouse,
            "warehouse_dbus": _round(sum(_num(r["dbus"]) for r in found)),
            "warehouse_cost": money["cost"],
            "warehouse_currency": currency,
            "warehouse_price": money["price"],
            "warehouse_other": _other_currencies(found, currency),
            "warehouse_unpriced_dbus": _round(sum(_unpriced(r) for r in found)),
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
            "price": "none",
            "currencies": [],
            "failed_runs": 0,
            "wasted_dbus": 0.0,
            "wasted_cost": 0.0,
            "wasted_price": "none",
            "wasted_currencies": [],
            "wasted_percent": 0.0,
        },
        "wasted_capped": False,
        "month_billed": False,
        "money_measured": False,
        "month_price": "none",
        "jobs_with_usage": 0,
        "daily": [],
        "by_job": [],
        "unlisted_unpriced": 0,
        "usage": {},
        "wasted": [],
        "budget": {"state": "none", "limits": {}, "alerts": [], "burn": {}},
    }


def _partial(month: Sequence[Mapping[str, Any]], currency: str, *, capped: bool) -> tuple[str, ...]:
    """Name the budget limits whose month-to-date is only a part: jobs left unread, or money left out."""
    if capped:
        return ("dbus", "cost")
    left_out = any(_num(r["unpriced_dbus"]) or not _in(r, currency) for r in month)
    return ("cost",) if left_out else ()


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
    for job, entry in found.items():
        money = price_of([r for r in rows if str(r["job_id"]) == job], currency)
        entry["price"], entry["currencies"] = money["price"], money["currencies"]
        burned = price_of([r for r in failed if str(r["job_id"]) == job and _num(r["dbus"])], currency)
        entry["wasted_price"], entry["wasted_currencies"] = burned["price"], burned["currencies"]
    ordered = sorted(found.values(), key=lambda e: (e["price"] == "none", -e["cost"], -e["dbus"], e["name"].lower()))
    by_money = any(e["cost"] for e in ordered)  # the share is of money when any is priced, else of DBU
    total = sum(e["cost" if by_money else "dbus"] for e in ordered)
    for entry in ordered:
        entry["share_percent"] = _round(entry["cost" if by_money else "dbus"] / total * 100) if total else 0.0
        for key in ("dbus", "cost", "wasted_dbus", "wasted_cost"):
            entry[key] = _round(entry[key])
    return ordered


def _listed(ordered: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return the jobs of the list: the ``_TOP`` costliest priced, then ``_TOP_UNPRICED`` unpriced by DBU at most."""
    priced = [e for e in ordered if e["price"] != "none"][:_TOP]
    return priced + [e for e in ordered if e["price"] == "none"][:_TOP_UNPRICED]


def _runs(rows: Sequence[Mapping[str, Any]]) -> list[list[Mapping[str, Any]]]:
    """Group the failed-run rows (one per currency of a run) by run, in the order they came."""
    runs: dict[tuple[str, str], list[Mapping[str, Any]]] = {}
    for row in rows:
        runs.setdefault((str(row["job_id"]), str(row["run_id"])), []).append(row)
    return list(runs.values())


def _wasted(
    runs: Sequence[Sequence[Mapping[str, Any]]], titles: Mapping[str, str], currency: str
) -> list[dict[str, Any]]:
    return [
        {
            "job_id": str(rows[0]["job_id"]),
            "job_name": titles.get(str(rows[0]["job_id"]), str(rows[0]["job_id"])),
            "run_id": str(rows[0]["run_id"]),
            "started": str(rows[0]["started"]),
            "result": str(rows[0]["result"]),
            "dbus": _round(sum(_num(r["dbus"]) for r in rows)),
            **price_of(rows, currency),
        }
        for rows in runs
    ]


class SystemTablesUsageProvider:
    """A :class:`bricksmith.ops.report.UsageProvider` over the billing system tables.

    ``usage(task_id)`` returns the DBU the project's jobs named ``task_id`` spent in the window, or ``None`` when no
    such job is in the project or none has usage. Databricks lets jobs share a name: their DBU is added and the answer
    carries ``jobs``, how many have the name, when it is more than one. A job with no name goes under its number.
    ``jobs`` lists the project's ``(job_id, name)`` pairs; the answer is read once and kept for ``cache_seconds``.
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
        self._found: tuple[datetime, dict[str, tuple[float, int]]] | None = None
        self._lock = threading.Lock()

    def _spend(self) -> dict[str, tuple[float, int]]:
        with self._lock:
            now = self.source._now()  # noqa: SLF001 - the provider and its source share one clock
            if self._found and (now - self._found[0]).total_seconds() < self.cache_seconds:
                return self._found[1]
            listed = list(self.jobs())
            names = {str(job_id): str(name or job_id) for job_id, name in listed}
            read = self.source.overview([job_id for job_id, _ in listed], self.days)
            added: dict[str, float] = defaultdict(float)
            for job_id, dbus in read["usage"].items():
                added[names.get(str(job_id), str(job_id))] += float(dbus)
            sharing = Counter(names.values())
            spend = {name: (_round(dbus), sharing[name]) for name, dbus in added.items()}
            self._found = (now, spend)
            return spend

    def usage(self, task_id: str) -> Mapping[str, Any] | None:
        """Return ``{"value", "unit", "source"}`` for the jobs named ``task_id``, or ``None`` when none is reported.

        ``jobs`` is added when more than one job has the name.
        """
        value, jobs = self._spend().get(task_id, (0.0, 0))
        if not value:
            return None
        found = {"value": value, "unit": UNIT, "source": tables.USAGE}
        return {**found, "jobs": jobs} if jobs > 1 else found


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
    "price_of",
    "wasted_sql",
]
