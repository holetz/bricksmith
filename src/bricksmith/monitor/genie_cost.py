"""Genie agent spend against declared monthly budgets: cost per answered message and one alert per breached budget.

The rows are the ``agent_cost`` and ``messages`` kinds of :class:`bricksmith.tasks.GenieUsageTable` (columns by name),
read from the tables in a job or from row files on a laptop. Everything here is pure Python: no Spark, no SDK.

Spend is the agents' SQL list cost (the model line carries no agent id and is never attributed here). An answered
message is one that did not fail. Each agent with a :class:`GenieBudget` gets one ``genie_budget_used`` measurement for
the month (spend over the budget) and at most one ``genie_budget`` alert: the highest threshold its spend crossed.
Days still inside the completeness window count too, since a partial day can only under-report spend; the report
names the last complete day.
"""

from __future__ import annotations

import math
import tomllib
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from bricksmith.errors import ValidationError
from bricksmith.monitor.measure import UNAVAILABLE, Measurement
from bricksmith.ops.notify import AlertEvent

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

KIND = "genie_budget"
SPEND = "genie_sql_cost"
ANSWERED = "genie_answered"
COST_PER_ANSWER = "genie_cost_per_answer"
BUDGET_USED = "genie_budget_used"
METRICS = (SPEND, ANSWERED, COST_PER_ANSWER, BUDGET_USED)
DEFAULT_THRESHOLDS = (0.8, 1.0)


@dataclass(frozen=True)
class GenieBudget:
    """A monthly list-cost budget for one agent (its space id), with the fractions of it that alert."""

    agent: str
    monthly: float
    thresholds: tuple[float, ...] = DEFAULT_THRESHOLDS

    def __post_init__(self) -> None:
        """Refuse an empty agent, a budget that is not a positive number and a threshold that is not positive."""
        if not isinstance(self.agent, str) or not self.agent:
            msg = f"a Genie budget needs an agent (space id), got {self.agent!r}"
            raise ValidationError(msg)
        monthly = self.monthly
        if (
            isinstance(monthly, bool)
            or not isinstance(monthly, int | float)
            or not math.isfinite(monthly)
            or monthly <= 0
        ):
            msg = f"budget for {self.agent}: monthly must be a positive number, got {monthly!r}"
            raise ValidationError(msg)
        bad = [t for t in self.thresholds if isinstance(t, bool) or not isinstance(t, int | float) or t <= 0]
        if not self.thresholds or bad:
            msg = (
                f"budget for {self.agent}: thresholds must be positive fractions of the budget, got {self.thresholds!r}"
            )
            raise ValidationError(msg)
        object.__setattr__(self, "thresholds", tuple(sorted(float(t) for t in self.thresholds)))


def budgets_from(items: Sequence[Mapping[str, Any]]) -> tuple[GenieBudget, ...]:
    """Return the budgets declared as mappings of :class:`GenieBudget` fields (a JSON list, for instance)."""
    budgets = []
    for item in items:
        fields = dict(item)
        if "thresholds" in fields:
            fields["thresholds"] = tuple(fields["thresholds"])
        budgets.append(GenieBudget(**fields))
    agents = [budget.agent for budget in budgets]
    twice = sorted({agent for agent in agents if agents.count(agent) > 1})
    if twice:
        msg = f"one budget per agent; declared twice: {', '.join(twice)}"
        raise ValidationError(msg)
    return tuple(budgets)


_BUDGET_KEYS = frozenset({"monthly", "thresholds"})


def load_budgets(project: Path | str = ".") -> tuple[GenieBudget, ...]:
    """Return the budgets of ``[genie.budgets.<agent>]`` in ``bricksmith.toml`` (``monthly``, ``thresholds``).

    The key is the declared agent key (or a space id); a missing file or table declares none, and an unknown key or a
    bad value is a :class:`ValidationError` naming the table.
    """
    from bricksmith.tasks.project import PROJECT_FILE  # noqa: PLC0415 - loaded where used

    path = Path(project) / PROJECT_FILE
    if not path.is_file():
        return ()
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as error:
        msg = f"{PROJECT_FILE} is not valid TOML: {error}"
        raise ValidationError(msg) from None
    genie = data.get("genie", {})
    table = genie.get("budgets", {}) if isinstance(genie, dict) else None
    if not isinstance(table, dict):
        msg = f"{PROJECT_FILE}: [genie] and [genie.budgets] must be tables"
        raise ValidationError(msg)
    items = []
    for agent, entry in table.items():
        where = f"{PROJECT_FILE}: [genie.budgets.{agent}]"
        if not isinstance(entry, dict) or "monthly" not in entry:
            msg = f"{where} must be a table with a monthly budget"
            raise ValidationError(msg)
        unknown = sorted(set(entry) - _BUDGET_KEYS)
        if unknown:
            msg = f"{where}: unknown keys {', '.join(unknown)}; expected {', '.join(sorted(_BUDGET_KEYS))}"
            raise ValidationError(msg)
        thresholds = entry.get("thresholds", DEFAULT_THRESHOLDS)
        if not isinstance(thresholds, list | tuple):
            msg = f"{where}: thresholds must be a list of fractions"
            raise ValidationError(msg)
        items.append({"agent": agent, "monthly": entry["monthly"], "thresholds": tuple(thresholds)})
    try:
        return budgets_from(items)
    except ValidationError as error:
        msg = f"{PROJECT_FILE}: [genie.budgets]: {error.message}"
        raise ValidationError(msg) from None


def _day(value: object) -> date | None:
    if isinstance(value, datetime):
        return (value if value.tzinfo else value.replace(tzinfo=UTC)).astimezone(UTC).date()
    if isinstance(value, date):
        return value
    text = "" if value is None else str(value).strip()
    try:
        return date.fromisoformat(text[:10]) if text else None
    except ValueError:
        return None


def _flag(value: object) -> bool:
    return value is True or str(value).strip().lower() in ("true", "1")


def _cost(value: object) -> float | None:
    if value is None or str(value).strip() == "":
        return None
    return float(value)  # type: ignore[arg-type]


def _in(day: date, month: str) -> bool:
    return day.isoformat()[:7] == month


def daily_rows(
    agent_cost: Iterable[Mapping[str, Any]], messages: Iterable[Mapping[str, Any]], *, month: str
) -> list[dict[str, Any]]:
    """Return one row per agent and day of ``month``: SQL list cost, answered messages and cost per answer.

    A day holding both ``attributed`` and ``estimate`` cost rows counts the attributed ones only; an attributed row
    with no cost does not displace the estimate.
    """
    days: dict[tuple[str, date], dict[str, Any]] = {}
    agent_cost = list(agent_cost)  # read twice below; a generator would be spent
    # An agent-day is counted once: the platform's attributed rows win over the estimate rows of the same day,
    # unless they carry no cost, which would erase the estimate and put nothing in its place.
    # Cost is parsed only on rows the monitor uses (an agent-day of the month), so a malformed cost on a row it would
    # skip anyway never takes the monitor down.
    attributed = {
        (agent, day)
        for row in agent_cost
        if str(row.get("method") or "").strip().lower() == "attributed"
        and (agent := str(row.get("space_id") or ""))
        and (day := _day(row.get("usage_date")))
        and _in(day, month)
        and _cost(row.get("list_cost")) is not None
    }
    for row in agent_cost:
        day, agent = _day(row.get("usage_date")), str(row.get("space_id") or "")
        if not agent or day is None or not _in(day, month):
            continue
        if (agent, day) in attributed and str(row.get("method") or "").strip().lower() != "attributed":
            continue
        item = days.setdefault((agent, day), {"list_cost": None, "answered": 0, "complete": True})
        cost = _cost(row.get("list_cost"))
        if cost is not None:
            item["list_cost"] = (item["list_cost"] or 0.0) + cost
        item["complete"] = item["complete"] and _flag(row.get("complete", True))
    for row in messages:
        day = _day(row.get("created_date") or row.get("created_at"))
        agent = str(row.get("space_id") or "")
        if not agent or day is None or not _in(day, month) or _flag(row.get("failed")):
            continue
        item = days.setdefault((agent, day), {"list_cost": None, "answered": 0, "complete": True})
        item["answered"] += 1
    rows = []
    for (agent, day), item in sorted(days.items()):
        spent, answered = item["list_cost"], item["answered"]
        per_answer = spent / answered if spent is not None and answered else None
        rows.append({
            "agent": agent, "day": day.isoformat(), "list_cost": spent, "answered": answered,
            "cost_per_answer": per_answer, "complete": item["complete"],
        })  # fmt: skip
    return rows


def _measurement(metric: str, agent: str, value: float | None, *, count: int, detail: Mapping[str, Any]) -> Measurement:
    if value is None:
        return Measurement(metric, agent, "", None, status=UNAVAILABLE, reason="no answered message", count=count)
    return Measurement(metric, agent, "", float(value), count=count, detail=detail)


def cost_measurements(daily: Sequence[Mapping[str, Any]], budgets: Sequence[GenieBudget] = ()) -> list[Measurement]:
    """Return month-to-date spend, answered messages, cost per answer and, with a budget, the share of it used."""
    agents: dict[str, dict[str, Any]] = {}
    for row in daily:
        item = agents.setdefault(str(row["agent"]), {"spent": 0.0, "answered": 0, "days": 0, "complete_through": ""})
        item["spent"] += row["list_cost"] or 0.0
        item["answered"] += int(row["answered"])
        item["days"] += 1
        if row["complete"] and row["day"] > item["complete_through"]:
            item["complete_through"] = row["day"]
    limits = {budget.agent: budget for budget in budgets}
    measurements: list[Measurement] = []
    for agent in sorted(set(agents) | set(limits)):
        item = agents.get(agent, {"spent": 0.0, "answered": 0, "days": 0, "complete_through": ""})
        detail = {"complete_through": item["complete_through"], "spent": item["spent"]}
        spent, answered = item["spent"], item["answered"]
        measurements.append(_measurement(SPEND, agent, spent, count=item["days"], detail=detail))
        measurements.append(_measurement(ANSWERED, agent, answered, count=item["days"], detail=detail))
        measurements.append(
            _measurement(COST_PER_ANSWER, agent, spent / answered if answered else None, count=answered, detail=detail)
        )
        if agent in limits:
            budget = limits[agent]
            used = {**detail, "monthly": budget.monthly, "thresholds": list(budget.thresholds)}
            measurements.append(
                _measurement(BUDGET_USED, agent, spent / budget.monthly, count=item["days"], detail=used)
            )
    return measurements


def budget_alerts(
    measurements: Sequence[Measurement], budgets: Sequence[GenieBudget], *, month: str, run_id: str = "",
    occurred_at: str = "",
) -> list[AlertEvent]:  # fmt: skip
    """Return at most one ``genie_budget`` alert per agent: the highest threshold its month-to-date spend crossed.

    A threshold at or above the whole budget is ``critical``; one below it is a ``warning``.
    """
    limits = {budget.agent: budget for budget in budgets}
    events: list[AlertEvent] = []
    for m in measurements:
        if m.metric != BUDGET_USED or m.value is None or m.subject not in limits:
            continue
        budget = limits[m.subject]
        crossed = [t for t in budget.thresholds if m.value >= t]
        if not crossed:
            continue
        threshold = crossed[-1]
        spent = float(m.detail.get("spent", 0.0))
        events.append(
            AlertEvent(
                kind=KIND,
                subject=f"{m.subject}:{KIND}:{month}:{threshold:g}",
                message=(
                    f"Genie agent {m.subject}: {month} spend {spent:.6g} is {m.value:.0%} of its budget "
                    f"{budget.monthly:g} (threshold {threshold:.0%})"
                ),
                severity="critical" if threshold >= 1 else "warning",
                error_class="budget",
                run_id=run_id,
                occurred_at=occurred_at,
                details={
                    "agent": m.subject, "month": month, "spent": spent, "budget": budget.monthly,
                    "used": m.value, "threshold": threshold,
                    "complete_through": m.detail.get("complete_through", ""),
                },
            )
        )  # fmt: skip
    return events


@dataclass(frozen=True)
class GenieCostReport:
    """Daily rows, measurements and fired budget alerts of one Genie cost check."""

    month: str
    daily: tuple[Mapping[str, Any], ...]
    measurements: tuple[Measurement, ...]
    alerts: tuple[AlertEvent, ...]

    def to_dict(self) -> dict[str, Any]:
        """Return the serializable form."""
        return {
            "alerts": [alert.to_dict() for alert in self.alerts],
            "daily": [dict(row) for row in self.daily],
            "measurements": [measurement.to_dict() for measurement in self.measurements],
            "month": self.month,
        }

    def to_text(self) -> str:
        """Return one line per measurement and per alert."""
        lines = [
            f"{m.subject} {m.metric} = " + (f"{m.value:.6g}" if m.value is not None else m.reason)
            for m in self.measurements
        ]
        lines += [f"ALERT [{alert.severity}] {alert.message}" for alert in self.alerts]
        return "\n".join(lines) if lines else f"no Genie cost rows in {self.month}"


def _month(value: str) -> str:
    try:
        datetime.strptime(value, "%Y-%m")  # noqa: DTZ007 - a calendar month, no time
    except ValueError:
        msg = f"month must be YYYY-MM, got {value!r}"
        raise ValidationError(msg) from None
    return value


def monitor_genie_cost(  # noqa: PLR0913 - the rows, the budgets and the month
    agent_cost: Iterable[Mapping[str, Any]], messages: Iterable[Mapping[str, Any]] = (),
    budgets: Sequence[GenieBudget] = (), *, month: str, run_id: str = "", occurred_at: str = "",
) -> GenieCostReport:  # fmt: skip
    """Measure ``month`` of the rows against ``budgets`` and return the alerts they fire."""
    chosen = _month(month)
    daily = daily_rows(agent_cost, messages, month=chosen)
    measurements = cost_measurements(daily, budgets)
    alerts = budget_alerts(measurements, budgets, month=chosen, run_id=run_id, occurred_at=occurred_at)
    return GenieCostReport(chosen, tuple(daily), tuple(measurements), tuple(alerts))


__all__ = [
    "KIND",
    "METRICS",
    "GenieBudget",
    "GenieCostReport",
    "budget_alerts",
    "budgets_from",
    "cost_measurements",
    "daily_rows",
    "load_budgets",
    "monitor_genie_cost",
]
