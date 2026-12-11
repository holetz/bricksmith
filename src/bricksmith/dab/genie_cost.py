"""Genie cost per agent: the SQL each agent runs, priced within its warehouse line, and the model DBUs apart.

:mod:`bricksmith.dab.genie_usage` calls :func:`agent_cost` and :func:`model_cost` for the ``agent_cost`` and
``model_cost`` kinds of :class:`~bricksmith.tasks.genie_usage.GenieUsageTable`, with a SQL runner returning row
mappings. Everything else here is pure: the row functions take the statements' results, so tests pass synthetic rows.

A Genie agent's cost has two parts. The SQL it runs is billed by the warehouse; ``estimate`` gives each agent the share
of the warehouse's daily list cost its queries' duration takes in ``system.query.history`` (every query on the
warehouse counts in the whole), ``attributed`` reads ``system.billing.attributed_cost``. Either way the agents' total on
one warehouse and day never exceeds that warehouse's line. The model usage is billed under a ``GENIE`` origin product
without the agent id, so it is reported by surface, identity type and SKU only. Prices come from
``system.billing.list_prices``: a SKU with no price in force, or a zero price, is free and carries no list cost.
"""

from __future__ import annotations

import logging
import re
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING, Any

from bricksmith.billing import tables
from bricksmith.billing.pricing import priced_usage
from bricksmith.billing.probe import UNAVAILABLE, probe

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping, Sequence

_PRICED = priced_usage()
#: Each warehouse's daily list cost (every SKU), from billable usage joined with the price in force.
_WAREHOUSE_SQL = (
    "SELECT u.usage_date AS usage_date, u.usage_metadata.warehouse_id AS warehouse_id, "
    f"{_PRICED.money} AS list_cost {_PRICED.from_clause} "
    "WHERE u.usage_metadata.warehouse_id IN ({ids}) AND u.usage_date >= date_sub(current_date(), {days}) "
    "GROUP BY u.usage_date, u.usage_metadata.warehouse_id"
)
#: Every query on the warehouses, per day, agent (null for a query no agent ran) and run-as identity.
_QUERY_SQL = (
    "SELECT to_date(start_time) AS usage_date, compute.warehouse_id AS warehouse_id, "  # noqa: S608
    "query_source.genie_space_id AS space_id, executed_by AS identity, COUNT(*) AS queries, "
    "SUM(total_duration_ms) AS duration_ms "
    f"FROM {tables.QUERY_HISTORY} "
    "WHERE compute.warehouse_id IN ({ids}) AND start_time >= date_sub(current_date(), {days}) "
    "GROUP BY to_date(start_time), compute.warehouse_id, query_source.genie_space_id, executed_by"
)
#: The platform's attributed SQL cost per day, warehouse and agent (beta table).
_ATTRIBUTED_SQL = (
    "SELECT usage_date, warehouse_id, genie_space_id AS space_id, SUM(attributed_list_cost) AS list_cost "  # noqa: S608
    f"FROM {tables.ATTRIBUTED_COST} "
    "WHERE warehouse_id IN ({ids}) AND genie_space_id IS NOT NULL AND usage_date >= date_sub(current_date(), {days}) "
    "GROUP BY usage_date, warehouse_id, genie_space_id"
)
#: The Genie model usage per day, surface, run-as identity and SKU, with the list cost in force (null when unpriced).
_MODEL_SQL = (
    "SELECT u.usage_date AS usage_date, u.usage_metadata.genie.surface AS surface, "
    "u.identity_metadata.run_as AS identity, u.sku_name AS sku_name, u.usage_unit AS usage_unit, "
    f"SUM(u.usage_quantity) AS quantity, {_PRICED.money} AS list_cost "
    f"{_PRICED.from_clause} "
    "WHERE u.billing_origin_product LIKE 'GENIE%' AND u.usage_date >= date_sub(current_date(), {days}) "
    "GROUP BY u.usage_date, u.usage_metadata.genie.surface, u.identity_metadata.run_as, u.sku_name, u.usage_unit"
)
_UUID = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
USER = "user"
SERVICE_PRINCIPAL = "service_principal"
UNKNOWN = "unknown"
ESTIMATE = "estimate"
ATTRIBUTED = "attributed"
LOG = logging.getLogger(__name__)


def _ids(warehouses: Sequence[str]) -> str:
    """Quote the warehouse ids; they are validated plain identifiers (``usage_warehouses``)."""
    return ", ".join(f"'{warehouse}'" for warehouse in warehouses)


def warehouse_sql(warehouses: Sequence[str], days: int) -> str:
    """Return the statement summing each declared warehouse's daily list cost over ``days``."""
    return _WAREHOUSE_SQL.format(ids=_ids(warehouses), days=int(days))


def query_sql(warehouses: Sequence[str], days: int) -> str:
    """Return the statement counting every query on the declared warehouses per day, agent and identity."""
    return _QUERY_SQL.format(ids=_ids(warehouses), days=int(days))


def attributed_sql(warehouses: Sequence[str], days: int) -> str:
    """Return the statement reading the attributed SQL cost of each agent on the declared warehouses."""
    return _ATTRIBUTED_SQL.format(ids=_ids(warehouses), days=int(days))


def model_sql(days: int) -> str:
    """Return the statement reading the Genie model usage per day, surface, identity and SKU."""
    return _MODEL_SQL.format(days=int(days))


def identity_type(identity: object) -> str:
    """Return ``service_principal`` for an application id (a UUID), ``user`` for an e-mail, else ``unknown``.

    An empty identity has no type and returns the empty string.
    """
    text = "" if identity is None else str(identity).strip()
    if not text:
        return ""
    if _UUID.match(text):
        return SERVICE_PRINCIPAL
    return USER if "@" in text else UNKNOWN


def _day(value: object) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str) and value:
        return date.fromisoformat(value[:10])
    return None


def _number(value: object) -> float | None:
    return None if value is None else float(value)  # type: ignore[arg-type]


def complete(day: date | None, today: date, latency_days: int) -> bool:
    """Return whether ``day`` is older than the completeness window of ``latency_days`` days ending ``today``."""
    return day is not None and (today - day) >= timedelta(days=latency_days)


def _lines(warehouse: Iterable[Mapping[str, Any]]) -> dict[tuple[date | None, str], float | None]:
    """Return each ``(day, warehouse)`` list cost; a line whose rows carry no price stays ``None``."""
    lines: dict[tuple[date | None, str], float | None] = {}
    for row in warehouse:
        key = (_day(row.get("usage_date")), str(row.get("warehouse_id") or ""))
        cost = _number(row.get("list_cost"))
        if cost is not None:
            lines[key] = (lines.get(key) or 0.0) + cost
        else:
            lines.setdefault(key, None)
    return lines


def _estimate(
    lines: Mapping[tuple[date | None, str], float | None], queries: Iterable[Mapping[str, Any]], *, by_identity: bool
) -> dict[tuple[Any, ...], dict[str, Any]]:
    """Give each agent its duration share of the warehouse line; queries no agent ran count in the whole only."""
    rows = list(queries)
    totals: dict[tuple[date | None, str], float] = {}
    for row in rows:
        key = (_day(row.get("usage_date")), str(row.get("warehouse_id") or ""))
        totals[key] = totals.get(key, 0.0) + (_number(row.get("duration_ms")) or 0.0)
    found: dict[tuple[Any, ...], dict[str, Any]] = {}
    for row in rows:
        space = str(row.get("space_id") or "")
        if not space:
            continue
        day, warehouse = _day(row.get("usage_date")), str(row.get("warehouse_id") or "")
        kind = identity_type(row.get("identity"))
        who = str(row.get("identity") or "") if by_identity else ""
        item = found.setdefault(
            (day, space, warehouse, kind, who),
            {"queries": 0, "duration_ms": 0.0, "list_cost": None, "warehouse_list_cost": lines.get((day, warehouse))},
        )
        duration = _number(row.get("duration_ms")) or 0.0
        item["queries"] += int(row.get("queries") or 0)
        item["duration_ms"] += duration
        line, total = lines.get((day, warehouse)), totals.get((day, warehouse), 0.0)
        if line is not None:
            item["list_cost"] = (item["list_cost"] or 0.0) + (line * duration / total if total else 0.0)
    for item in found.values():
        item.update(method=ESTIMATE, capped=False)
    return found


def _attributed(
    lines: Mapping[tuple[date | None, str], float | None], attributed: Iterable[Mapping[str, Any]]
) -> dict[tuple[Any, ...], dict[str, Any]]:
    """Read each agent's attributed cost; agents that together exceed a known warehouse line are scaled down to it."""
    found: dict[tuple[Any, ...], dict[str, Any]] = {}
    for row in attributed:
        space = str(row.get("space_id") or "")
        if not space:
            continue
        day, warehouse = _day(row.get("usage_date")), str(row.get("warehouse_id") or "")
        item = found.setdefault(
            (day, space, warehouse, "", ""),
            {
                "queries": None,
                "duration_ms": None,
                "list_cost": 0.0,
                "warehouse_list_cost": lines.get((day, warehouse)),
            },
        )
        item["list_cost"] += _number(row.get("list_cost")) or 0.0
    sums: dict[tuple[date | None, str], float] = {}
    for (day, _space, warehouse, _kind, _who), item in found.items():
        sums[(day, warehouse)] = sums.get((day, warehouse), 0.0) + item["list_cost"]
    for (day, _space, warehouse, _kind, _who), item in found.items():
        line, total = lines.get((day, warehouse)), sums[(day, warehouse)]
        capped = line is not None and total > line
        if capped:
            item["list_cost"] = item["list_cost"] * line / total  # type: ignore[operator]
        item.update(method=ATTRIBUTED, capped=capped)
    return found


def agent_cost_rows(  # noqa: PLR0913 - the three sources and the row options
    warehouse: Iterable[Mapping[str, Any]], queries: Iterable[Mapping[str, Any]] = (),
    attributed: Iterable[Mapping[str, Any]] | None = None, *, by_identity: bool = False, today: date,
    latency_days: int, loaded_at: datetime,
) -> list[dict[str, Any]]:  # fmt: skip
    """Return the ``agent_cost`` rows: each agent's SQL cost per day, warehouse and identity, within the line.

    With ``attributed`` rows the method is ``attributed`` (no identity split: the table has none); otherwise the
    ``queries`` rows give each agent its duration share of the warehouse line. A day whose warehouse line has no price
    yet leaves the estimate's list cost null.
    """
    lines = _lines(warehouse)
    found = (
        _attributed(lines, attributed) if attributed is not None else _estimate(lines, queries, by_identity=by_identity)
    )
    rows: list[dict[str, Any]] = []
    for (day, space, warehouse_id, kind, who), item in sorted(found.items(), key=lambda pair: str(pair[0])):
        rows.append({
            "usage_date": day, "space_id": space, "warehouse_id": warehouse_id, "identity_type": kind,
            "identity": who, "method": item["method"], "queries": item["queries"],
            "duration_ms": item["duration_ms"], "list_cost": item["list_cost"],
            "warehouse_list_cost": item["warehouse_list_cost"], "capped": item["capped"],
            "complete": complete(day, today, latency_days), "loaded_at": loaded_at,
        })  # fmt: skip
    return rows


def model_cost_rows(
    usage: Iterable[Mapping[str, Any]], *, by_identity: bool = False, today: date, latency_days: int,
    loaded_at: datetime,
) -> list[dict[str, Any]]:  # fmt: skip
    """Return the ``model_cost`` rows: Genie model usage per day, surface, identity type and SKU.

    A group with no list cost, or a zero one, is ``free`` and its list cost is null; a free SKU is never priced.
    """
    found: dict[tuple[Any, ...], dict[str, Any]] = {}
    for row in usage:
        day = _day(row.get("usage_date"))
        kind = identity_type(row.get("identity"))
        who = str(row.get("identity") or "") if by_identity else ""
        key = (day, str(row.get("surface") or ""), kind, who, str(row.get("sku_name") or ""))
        item = found.setdefault(key, {"usage_unit": row.get("usage_unit"), "quantity": 0.0, "list_cost": None})
        item["quantity"] += _number(row.get("quantity")) or 0.0
        cost = _number(row.get("list_cost"))
        if cost is not None:
            item["list_cost"] = (item["list_cost"] or 0.0) + cost
    rows: list[dict[str, Any]] = []
    for (day, surface, kind, who, sku), item in sorted(found.items(), key=lambda pair: str(pair[0])):
        free = not item["list_cost"]
        rows.append({
            "usage_date": day, "surface": surface, "identity_type": kind, "identity": who, "sku_name": sku,
            "usage_unit": item["usage_unit"], "free": free, "quantity": item["quantity"],
            "list_cost": None if free else item["list_cost"], "complete": complete(day, today, latency_days),
            "loaded_at": loaded_at,
        })  # fmt: skip
    return rows


def _today(now: datetime) -> date:
    return now.astimezone(UTC).date()


def agent_cost(
    options: Mapping[str, Any], sql: Callable[[str], Sequence[Mapping[str, Any]]], now: datetime,
    notes: list[str] | None = None,
) -> list[dict[str, Any]]:  # fmt: skip
    """Run the statements the option's method needs and return the ``agent_cost`` rows.

    The ``attributed`` method reads a Beta table: when the probe finds it unavailable the estimate runs instead and the
    reason is appended to ``notes`` (and logged); an ``unknown`` answer keeps the attributed read, which raises its own
    error if the table is unreadable.
    """
    warehouses, days = options["warehouses"], int(options["cost_days"])
    method = options["sql_cost"]
    if method == ATTRIBUTED:
        availability = probe(sql, tables.ATTRIBUTED_COST)
        if availability.state == UNAVAILABLE:
            note = (
                f"sql_cost = 'attributed' needs {tables.ATTRIBUTED_COST}, which is unavailable "
                f"({availability.reason}); the estimate is used instead"
            )
            LOG.warning(note)
            if notes is not None:
                notes.append(note)
            method = ESTIMATE
    lines = sql(warehouse_sql(warehouses, days))
    if method == ATTRIBUTED:
        found = sql(attributed_sql(warehouses, days))
        return agent_cost_rows(
            lines, attributed=found, today=_today(now), latency_days=int(options["latency_days"]), loaded_at=now
        )
    return agent_cost_rows(
        lines, sql(query_sql(warehouses, days)), by_identity=bool(options["by_identity"]), today=_today(now),
        latency_days=int(options["latency_days"]), loaded_at=now,
    )  # fmt: skip


def model_cost(
    options: Mapping[str, Any], sql: Callable[[str], Sequence[Mapping[str, Any]]], now: datetime
) -> list[dict[str, Any]]:
    """Run the model usage statement and return the ``model_cost`` rows."""
    return model_cost_rows(
        sql(model_sql(int(options["cost_days"]))), by_identity=bool(options["by_identity"]), today=_today(now),
        latency_days=int(options["latency_days"]), loaded_at=now,
    )  # fmt: skip


__all__ = [
    "ATTRIBUTED",
    "ESTIMATE",
    "SERVICE_PRINCIPAL",
    "UNKNOWN",
    "USER",
    "agent_cost",
    "agent_cost_rows",
    "attributed_sql",
    "complete",
    "identity_type",
    "model_cost",
    "model_cost_rows",
    "model_sql",
    "query_sql",
    "warehouse_sql",
]
