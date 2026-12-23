"""The FinOps rules over the rows of the project cost table: pure functions, no workspace and no clock of their own.

Rows are plain mappings with the ``usage_daily`` columns (``usage_date``, ``usage_unit``, ``attribution``,
``resource_kind``, ``quantity``, ``list_cost``, ``currency``, ``priced``) and, for the waste rule, the ``wasted``
columns (``usage_date``, ``list_cost``, ``currency``). Six rules with stable codes:

====== ==============================================================================================
FO001  unattributed share of list cost in the window
FO002  daily anomaly per attribution: median plus ``k`` scaled MAD over the baseline
FO003  waste share: cost of failed runs over the cost of job usage
FO004  budget: month to date over a limit fails, a linear forecast over it is a warning
FO005  unpriced usage: quantity with no list price
FO006  top movers: attributions whose week-over-week cost grew most; informational
====== ==============================================================================================

Money is list price in the currency carrying the most of it; a second currency is reported apart and never added. A day
is complete once ``billing_lag_days`` have passed, and FO002 and FO006 look at complete days only. A finding states the
value and the threshold used. :func:`budget_state` is the one forecast rule, shared with the portal's Costs screen.
"""

from __future__ import annotations

import calendar
import statistics
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING, Any

from bricksmith.costs.attribution import UNATTRIBUTED
from bricksmith.costs.config import PROJECT_BUDGET

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from bricksmith.costs.config import CostsConfig
    from bricksmith.ops.budgets import Budgets

OK = "ok"
FAIL = "fail"
WARN = "warn"
INFO = "info"
UNKNOWN = "unknown"
#: Scales the median absolute deviation to a standard deviation for normal data.
MAD_SCALE = 1.4826
TITLES = {
    "FO001": "unattributed share",
    "FO002": "daily anomaly",
    "FO003": "waste share",
    "FO004": "budget",
    "FO005": "unpriced usage",
    "FO006": "top movers",
}


def _num(value: object) -> float:
    """Return a SQL or file value (a string, a number or nothing) as a float, ``0.0`` for nothing."""
    try:
        return float(value) if value is not None and value != "" else 0.0  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0.0


def _round(value: float) -> float:
    return round(value, 4)


def budget_state(
    daily: Mapping[str, tuple[float, float]], budgets: Budgets, today: date, *, partial: tuple[str, ...] = ()
) -> dict[str, Any]:
    """Evaluate the declared monthly limits against ``daily`` (day text → DBU, money) for the month of ``today``.

    Month-to-date is the sum of the days from the first of the month; the forecast is month-to-date over the elapsed
    days (today counts) times the days in the month. A limit is ``over`` when month-to-date exceeds it, ``forecast``
    when only the forecast does, else ``ok``; the burn-down is the limit minus the cumulative spend per day, with the
    forecast line from today to the month's end. The overall state is the heaviest of the declared limits, ``none``
    when no limit is declared.

    ``partial`` names the limits (``dbus``, ``cost``) whose spend in ``daily`` is only a part of the real one: such a
    limit is never ``ok`` but ``partial`` (``over`` and ``forecast`` still hold), and its alert says ``at least``.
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
    rank = {"none": 0, "ok": 1, "partial": 2, "forecast": 3, "over": 4}
    for index, (name, limit) in enumerate(limits.items()):
        if limit is None:
            continue
        per_day = {d: v[index] for d, v in month.items()}
        spent = sum(per_day.values())
        forecast = spent / elapsed * length
        floor = name in partial
        state = "over" if spent > limit else "forecast" if forecast > limit else "partial" if floor else "ok"
        at = "at least " if floor else ""
        label = "DBU" if name == "dbus" else "money (list price)"
        found["limits"][name] = {
            "limit": limit,
            "month_to_date": _round(spent),
            "forecast": _round(forecast),
            "state": state,
            "used_percent": _round(spent / limit * 100),
        }
        if state == "over":
            found["alerts"].append(f"Month-to-date {label} {at}{_round(spent):g} is over the budget of {limit:g}.")
        elif state == "forecast":
            found["alerts"].append(
                f"The forecast {label} {at}{_round(forecast):g} for {found['month']} exceeds the budget of {limit:g}."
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


@dataclass(frozen=True)
class Finding:
    """One finding of a rule: its code, status (``fail``, ``warn``, ``info`` or ``unknown``), subject and detail."""

    code: str
    status: str
    subject: str
    detail: str

    def to_dict(self) -> dict[str, str]:
        """Return the serializable form."""
        return {"code": self.code, "detail": self.detail, "status": self.status, "subject": self.subject}


@dataclass(frozen=True)
class Rule:
    """The result of one rule: its state, the value it measured, the threshold it used and its findings."""

    code: str
    state: str
    value: str
    threshold: str
    findings: tuple[Finding, ...] = ()

    @property
    def title(self) -> str:
        """Return the rule's name."""
        return TITLES[self.code]

    def to_dict(self) -> dict[str, Any]:
        """Return the serializable form."""
        return {
            "code": self.code,
            "findings": [f.to_dict() for f in self.findings],
            "state": self.state,
            "threshold": self.threshold,
            "title": self.title,
            "value": self.value,
        }


@dataclass(frozen=True)
class CheckReport:
    """The six rules over one window, the currency money is in and the currencies reported apart."""

    as_of: date
    currency: str
    other_currencies: dict[str, float]
    rules: tuple[Rule, ...]
    options: dict[str, Any] = field(default_factory=dict)

    @property
    def findings(self) -> tuple[Finding, ...]:
        """Return every finding, in rule order."""
        return tuple(f for rule in self.rules for f in rule.findings)

    @property
    def failed(self) -> bool:
        """Tell whether any rule failed."""
        return any(rule.state == FAIL for rule in self.rules)

    def to_dict(self) -> dict[str, Any]:
        """Return the serializable form."""
        return {
            "as_of": self.as_of.isoformat(),
            "currency": self.currency,
            "failed": self.failed,
            "options": self.options,
            "other_currencies": dict(sorted(self.other_currencies.items())),
            "rules": [rule.to_dict() for rule in self.rules],
        }

    def to_text(self) -> str:
        """Return the report as text: one line per rule and one per finding."""
        lines = [f"costs check as of {self.as_of.isoformat()} ({self.currency or 'no priced usage'})"]
        for rule in self.rules:
            lines.append(f"{rule.code} {rule.state:<7} {rule.title}: {rule.value} (threshold {rule.threshold})")
            lines += [f"    {f.status:<7} {f.subject}: {f.detail}" for f in rule.findings]
        if self.other_currencies:
            apart = ", ".join(f"{c} {v:g}" for c, v in sorted(self.other_currencies.items()))
            lines.append(f"reported apart, never added: {apart}")
        return "\n".join(lines)


def day_of(value: object) -> date | None:
    """Return the day of a ``date``, a ``datetime`` or an ISO text; ``None`` when it is none of them."""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def _priced(row: Mapping[str, Any]) -> bool:
    flag = row.get("priced")
    if flag is None or flag == "":
        return row.get("list_cost") not in (None, "")
    return str(flag).lower() not in ("false", "0")


def unpriced_of(row: Mapping[str, Any]) -> float:
    """Return the quantity of ``row`` with no list price: its ``unpriced_quantity``, else the old rule.

    A row without the column (stored before it existed) is wholly unpriced when it is not priced, else not at all.
    """
    carried = row.get("unpriced_quantity")
    if carried is not None and carried != "":
        return _num(carried)
    return 0.0 if _priced(row) else _num(row.get("quantity"))


def main_currency(rows: Sequence[Mapping[str, Any]]) -> str:
    """Return the currency carrying the most list cost (the first seen on a tie); ``""`` when none is priced."""
    money: dict[str, float] = defaultdict(float)
    for row in rows:
        if row.get("currency"):
            money[str(row["currency"])] += _num(row.get("list_cost"))
    return max(money, key=lambda c: money[c], default="")


def _other_currencies(rows: Sequence[Mapping[str, Any]], currency: str) -> dict[str, float]:
    other: dict[str, float] = defaultdict(float)
    for row in rows:
        if row.get("currency") and str(row["currency"]) != currency:
            other[str(row["currency"])] += _num(row.get("list_cost"))
    return {c: _round(v) for c, v in sorted(other.items())}


def _in(row: Mapping[str, Any], currency: str) -> bool:
    """Tell whether the money of ``row`` is in ``currency`` (an unpriced row has none)."""
    return bool(row.get("currency")) and str(row["currency"]) == currency


def _cost_by(
    rows: Sequence[Mapping[str, Any]], currency: str, key: str = "attribution"
) -> dict[str, dict[date, float]]:
    found: dict[str, dict[date, float]] = defaultdict(lambda: defaultdict(float))
    for row in rows:
        day = day_of(row.get("usage_date"))
        if day is not None and _in(row, currency):
            found[str(row.get(key))][day] += _num(row.get("list_cost"))
    return found


def _windowed(rows: Sequence[Mapping[str, Any]], start: date, end: date) -> list[Mapping[str, Any]]:
    return [r for r in rows if (d := day_of(r.get("usage_date"))) is not None and start <= d <= end]


def _share(part: float, whole: float) -> float:
    return part / whole if whole else 0.0


def _unattributed(rows: Sequence[Mapping[str, Any]], currency: str, config: CostsConfig) -> Rule:
    limit = f"<= {config.unattributed_max_share:.0%}"
    total = sum(_num(r.get("list_cost")) for r in rows if _in(r, currency))
    lost = sum(_num(r.get("list_cost")) for r in rows if _in(r, currency) and r.get("attribution") == UNATTRIBUTED)
    share = _share(lost, total)
    value = f"{share:.1%} of {_round(total):g} {currency}"
    if share <= config.unattributed_max_share:
        return Rule("FO001", OK, value, limit)
    detail = f"{_round(lost):g} {currency} ({share:.1%}) of the list cost is unattributed; threshold {limit}"
    return Rule("FO001", FAIL, value, limit, (Finding("FO001", FAIL, UNATTRIBUTED, detail),))


def _bound(values: Sequence[float], k: float) -> float:
    median = statistics.median(values)
    mad = statistics.median([abs(v - median) for v in values])
    return median + k * MAD_SCALE * mad


def _anomalies(rows: Sequence[Mapping[str, Any]], currency: str, config: CostsConfig, as_of: date) -> Rule:
    rule = f"median + {config.anomaly_k:g} x 1.4826 x MAD over {config.baseline_days} days, above {config.min_amount:g}"
    last = as_of - timedelta(days=config.billing_lag_days)
    days = [d for r in rows if (d := day_of(r.get("usage_date"))) is not None and d <= last]
    if not days or (last - min(days)).days + 1 < config.min_days:
        have = (last - min(days)).days + 1 if days else 0
        detail = f"{have} day(s) of history, fewer than min_days {config.min_days}: not enough history"
        found = (Finding("FO002", UNKNOWN, "history", detail),)
        return Rule("FO002", UNKNOWN, f"{have} day(s) of history", rule, found)
    recent = [last - timedelta(days=n) for n in range(config.recent_days - 1, -1, -1)]
    start = max(min(days), recent[0] - timedelta(days=config.baseline_days))
    baseline = [start + timedelta(days=n) for n in range((recent[0] - start).days)]
    if not baseline:
        detail = "no day of history before the judged days: not enough history"
        return Rule("FO002", UNKNOWN, "no baseline", rule, (Finding("FO002", UNKNOWN, "history", detail),))
    findings: list[Finding] = []
    series = _cost_by(rows, currency)
    for attribution in sorted(series):
        daily = series[attribution]
        bound = _bound([daily.get(d, 0.0) for d in baseline], config.anomaly_k)
        for day in recent:
            cost = daily.get(day, 0.0)
            if cost > bound and cost > config.min_amount:
                shown = f"{_round(cost):g} {currency} is above the bound {_round(bound):g}"
                detail = f"{day.isoformat()} cost {shown}; {rule}"
                findings.append(Finding("FO002", FAIL, attribution, detail))
    value = f"{len(findings)} anomalous day(s) in {config.recent_days} judged day(s)"
    return Rule("FO002", FAIL if findings else OK, value, rule, tuple(findings))


def _waste(
    rows: Sequence[Mapping[str, Any]], wasted: Sequence[Mapping[str, Any]] | None, currency: str, config: CostsConfig
) -> Rule:
    limit = f"<= {config.waste_max_share:.0%}"
    if wasted is None:
        return Rule("FO003", UNKNOWN, "no wasted-runs rows given", limit)
    jobs = sum(_num(r.get("list_cost")) for r in rows if _in(r, currency) and r.get("resource_kind") == "job")
    burned = sum(_num(r.get("list_cost")) for r in wasted if _in(r, currency))
    share = 1.0 if not jobs and burned else _share(burned, jobs)
    value = f"{share:.1%} ({_round(burned):g} of {_round(jobs):g} {currency})"
    if share <= config.waste_max_share:
        return Rule("FO003", OK, value, limit)
    detail = f"failed runs burned {_round(burned):g} {currency}, {share:.1%} of the job cost; threshold {limit}"
    return Rule("FO003", FAIL, value, limit, (Finding("FO003", FAIL, "failed runs", detail),))


def _budgets(rows: Sequence[Mapping[str, Any]], currency: str, config: CostsConfig, as_of: date) -> Rule:
    from bricksmith.ops.budgets import Budgets  # noqa: PLC0415 - loaded where used

    declared = ", ".join(f"{k} {v:g}" for k, v in sorted(config.budgets.items())) or "none declared"
    if not config.budgets:
        return Rule("FO004", OK, "no budget declared", declared)
    totals: dict[str, dict[str, list[float]]] = {"": defaultdict(lambda: [0.0, 0.0])}
    for row in rows:
        day = day_of(row.get("usage_date"))
        if day is None:
            continue
        cost = _num(row.get("list_cost")) if _in(row, currency) else 0.0
        dbus = _num(row.get("quantity")) if row.get("usage_unit") == "DBU" else 0.0
        for key in ("", str(row.get("attribution"))):
            cell = totals.setdefault(key, defaultdict(lambda: [0.0, 0.0]))[day.isoformat()]
            cell[0] += dbus
            cell[1] += cost
    findings: list[Finding] = []
    for name, limit in sorted(config.budgets.items()):
        daily = {d: (v[0], v[1]) for d, v in totals.get("" if name == PROJECT_BUDGET else name, {}).items()}
        state = budget_state(daily, Budgets(max_monthly_cost=limit), as_of)
        if state["state"] in ("over", "forecast"):
            subject = "project" if name == PROJECT_BUDGET else name
            status = FAIL if state["state"] == "over" else WARN
            detail = f"{state['alerts'][0]} Budget {name} {limit:g} {currency}."
            findings.append(Finding("FO004", status, subject, detail))
    worst = FAIL if any(f.status == FAIL for f in findings) else WARN if findings else OK
    value = f"{len(findings)} of {len(config.budgets)} budget(s) at risk"
    return Rule("FO004", worst, value, declared, tuple(findings))


def _unpriced(rows: Sequence[Mapping[str, Any]], config: CostsConfig) -> Rule:
    limit = f"<= {config.unpriced_max_quantity:g}"
    unpriced = [r for r in rows if unpriced_of(r)]
    quantity = sum(unpriced_of(r) for r in unpriced)
    value = f"{_round(quantity):g} unpriced"
    if quantity <= config.unpriced_max_quantity:
        return Rule("FO005", OK, value, limit)
    by_sku: dict[str, float] = defaultdict(float)
    for row in unpriced:
        by_sku[str(row.get("sku_name") or row.get("usage_unit") or "unknown")] += unpriced_of(row)
    findings = tuple(
        Finding("FO005", FAIL, sku, f"{_round(amount):g} of usage has no list price; threshold {limit}")
        for sku, amount in sorted(by_sku.items())
        if amount
    )
    return Rule("FO005", FAIL, value, limit, findings)


def _movers(rows: Sequence[Mapping[str, Any]], currency: str, config: CostsConfig, as_of: date) -> Rule:
    last = as_of - timedelta(days=config.billing_lag_days)
    week = last - timedelta(days=6)
    before = week - timedelta(days=7)
    limit = f"top {config.top}"
    moves: list[tuple[float, str, float, float]] = []
    for attribution, daily in _cost_by(rows, currency).items():
        now = sum(v for d, v in daily.items() if week <= d <= last)
        then = sum(v for d, v in daily.items() if before <= d < week)
        if now > then:
            moves.append((now - then, attribution, then, now))
    moves.sort(key=lambda m: (-m[0], m[1]))
    findings = tuple(
        Finding(
            "FO006",
            INFO,
            attribution,
            f"week to {last.isoformat()} cost {_round(now):g} {currency} against {_round(then):g} the week before "
            f"(+{_round(delta):g}); {limit}",
        )
        for delta, attribution, then, now in moves[: config.top]
    )
    return Rule("FO006", INFO if findings else OK, f"{len(findings)} attribution(s) grew", limit, findings)


def run_checks(
    rows: Sequence[Mapping[str, Any]],
    config: CostsConfig,
    as_of: date,
    wasted: Sequence[Mapping[str, Any]] | None = None,
) -> CheckReport:
    """Return the six rules over ``rows`` (the ``usage_daily`` rows) and ``wasted`` as of ``as_of``.

    FO001, FO003 and FO005 look at the ``window_days`` ending ``as_of``; FO002 and FO006 at complete days; FO004 at the
    month of ``as_of``. With no rows every rule is ``unknown``.
    """
    options = config.to_dict()
    if not rows:
        detail = "the cost table has no usage rows"
        rules = tuple(Rule(code, UNKNOWN, "no rows", "-", (Finding(code, UNKNOWN, "rows", detail),)) for code in TITLES)
        return CheckReport(as_of, "", {}, rules, options)
    currency = main_currency(rows)
    in_window = _windowed(rows, as_of - timedelta(days=config.window_days - 1), as_of)
    kept = [r for r in rows if (d := day_of(r.get("usage_date"))) is not None and d <= as_of]
    window_wasted = None if wasted is None else _windowed(wasted, as_of - timedelta(days=config.window_days - 1), as_of)
    rules = (
        _unattributed(in_window, currency, config),
        _anomalies(kept, currency, config, as_of),
        _waste(in_window, window_wasted, currency, config),
        _budgets(kept, currency, config, as_of),
        _unpriced(in_window, config),
        _movers(kept, currency, config, as_of),
    )
    return CheckReport(as_of, currency, _other_currencies(in_window, currency), rules, options)


__all__ = [
    "FAIL",
    "INFO",
    "OK",
    "TITLES",
    "UNKNOWN",
    "WARN",
    "CheckReport",
    "Finding",
    "Rule",
    "budget_state",
    "day_of",
    "main_currency",
    "run_checks",
    "unpriced_of",
]
