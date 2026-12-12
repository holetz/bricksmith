"""The cost statements and the rows they become: daily billed usage with its attribution, and the wasted runs.

The statements join billed usage with the list price in force through :func:`bricksmith.billing.priced_usage` and read
only the table names of :mod:`bricksmith.billing.tables`. Money is list price; ``effective_cost`` stays null because the
discounted cost table is not read here.
"""

from __future__ import annotations

import re
from datetime import date, datetime
from typing import TYPE_CHECKING, Any

from bricksmith.billing import tables
from bricksmith.billing.pricing import priced_usage
from bricksmith.costs.attribution import resolve

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    from bricksmith.costs.attribution import Resources

#: A run that ended in one of these result states wasted what it spent.
FAILED_RESULTS = ("FAILED", "ERROR", "TIMED_OUT")
_TAG = re.compile(r"^[A-Za-z_][A-Za-z0-9_.:-]*$")
_PRICED = priced_usage()


def _tag_columns(tag_keys: Sequence[str]) -> list[str]:
    """Return one ``tag_<n>`` select column per tag key; a key is a validated plain name, never a value."""
    for tag in tag_keys:
        if not _TAG.match(tag):
            msg = f"costs: tag key {tag!r} is not a plain name"
            raise ValueError(msg)
    return [f"u.custom_tags['{tag}'] AS tag_{index}" for index, tag in enumerate(tag_keys)]


def usage_sql(days: int, tag_keys: Sequence[str] = ()) -> str:
    """Return the statement of the billed usage per day, SKU and resource over the last ``days`` days.

    The usage is priced at the list price in force; ``unpriced`` is the quantity with no price, so a row with one is not
    reported as free.
    """
    tags = _tag_columns(tag_keys)
    extra = "".join(f", {column}" for column in tags)
    group_tags = "".join(f", u.custom_tags['{tag}']" for tag in tag_keys)
    return (
        "SELECT u.usage_date AS usage_date, u.workspace_id AS workspace_id, u.cloud AS cloud, "
        "u.sku_name AS sku_name, u.billing_origin_product AS billing_origin_product, u.usage_unit AS usage_unit, "
        "u.usage_metadata.job_id AS job_id, u.usage_metadata.warehouse_id AS warehouse_id, "
        f"u.identity_metadata.run_as AS run_as{extra}, "
        f"SUM(u.usage_quantity) AS quantity, {_PRICED.money} AS list_cost, {_PRICED.unpriced} AS unpriced, "
        f"MAX(p.currency_code) AS currency {_PRICED.from_clause} "
        f"WHERE u.usage_date >= date_sub(current_date(), {int(days)}) "
        "GROUP BY u.usage_date, u.workspace_id, u.cloud, u.sku_name, u.billing_origin_product, u.usage_unit, "
        f"u.usage_metadata.job_id, u.usage_metadata.warehouse_id, u.identity_metadata.run_as{group_tags}"
    )


def wasted_sql(days: int) -> str:
    """Return the statement of the failed job runs of the last ``days`` days and the usage each one burned."""
    failed = ", ".join(f"'{result}'" for result in FAILED_RESULTS)
    return (
        "WITH runs AS (SELECT job_id, run_id, MIN(period_start_time) AS started, "  # noqa: S608
        f"MAX_BY(result_state, period_end_time) AS result FROM {tables.JOB_RUN_TIMELINE} "
        f"WHERE period_start_time >= date_sub(current_date(), {int(days)}) GROUP BY job_id, run_id), "
        "spend AS (SELECT u.usage_metadata.job_run_id AS run_id, MAX(p.currency_code) AS currency, "
        f"SUM(u.usage_quantity) AS dbus, {_PRICED.money} AS cost {_PRICED.from_clause} "
        f"WHERE u.usage_unit = 'DBU' AND u.usage_date >= date_sub(current_date(), {int(days)}) "
        "GROUP BY u.usage_metadata.job_run_id) "
        "SELECT CAST(r.started AS DATE) AS usage_date, r.job_id AS job_id, r.run_id AS run_id, "
        "r.result AS result_state, "
        "COALESCE(s.dbus, 0) AS dbus, COALESCE(s.cost, 0) AS list_cost, s.currency AS currency "
        f"FROM runs r LEFT JOIN spend s ON r.run_id = s.run_id WHERE r.result IN ({failed})"
    )


def _day(value: object) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    return date.fromisoformat(value) if isinstance(value, str) else value  # type: ignore[return-value]


def _number(value: object) -> float | None:
    return None if value is None else float(value)  # type: ignore[arg-type]


def usage_rows(
    raw: Sequence[Mapping[str, Any]],
    *,
    resources: Resources,
    tag_keys: Sequence[str] = (),
    collected_at: datetime,
) -> list[dict[str, Any]]:
    """Return the ``usage_daily`` rows of the usage statement's result, each with its attribution."""
    rows: list[dict[str, Any]] = []
    for item in raw:
        tags = {tag: item.get(f"tag_{index}") for index, tag in enumerate(tag_keys)}
        job, warehouse = item.get("job_id"), item.get("warehouse_id")
        kind, identifier = ("job", job) if job else ("warehouse", warehouse) if warehouse else ("none", None)
        rows.append({
            "usage_date": _day(item.get("usage_date")), "workspace_id": item.get("workspace_id"),
            "cloud": item.get("cloud"), "sku_name": item.get("sku_name"),
            "billing_origin_product": item.get("billing_origin_product"), "usage_unit": item.get("usage_unit"),
            "resource_kind": kind, "resource_id": identifier or "", "run_as": item.get("run_as"),
            "quantity": _number(item.get("quantity")), "list_cost": _number(item.get("list_cost")),
            "currency": item.get("currency"), "priced": not _number(item.get("unpriced")),
            "unpriced_quantity": _number(item.get("unpriced")) or 0.0,
            "effective_cost": None,
            "attribution": resolve({"job_id": job, "warehouse_id": warehouse, "tags": tags}, resources, tag_keys),
            "collected_at": collected_at,
        })  # fmt: skip
    return rows


def wasted_rows(raw: Sequence[Mapping[str, Any]], *, collected_at: datetime) -> list[dict[str, Any]]:
    """Return the ``wasted`` rows of the wasted-runs statement's result."""
    return [
        {
            "usage_date": _day(item.get("usage_date")), "job_id": item.get("job_id"), "run_id": item.get("run_id"),
            "result_state": item.get("result_state"), "dbus": _number(item.get("dbus")),
            "list_cost": _number(item.get("list_cost")), "currency": item.get("currency"),
            "collected_at": collected_at,
        }
        for item in raw
    ]  # fmt: skip


def collect(  # noqa: PLR0913 - one call carries the kind, the source and the window
    kind: str,
    sql: Callable[[str], Sequence[Mapping[str, Any]]],
    *,
    days: int,
    resources: Resources,
    tag_keys: Sequence[str],
    collected_at: datetime,
) -> list[dict[str, Any]]:
    """Return the rows of ``kind`` (``usage_daily`` or ``wasted``) read through ``sql``."""
    if kind == "wasted":
        return wasted_rows(sql(wasted_sql(days)), collected_at=collected_at)
    raw = sql(usage_sql(days, tag_keys))
    return usage_rows(raw, resources=resources, tag_keys=tag_keys, collected_at=collected_at)


__all__ = ["FAILED_RESULTS", "collect", "usage_rows", "usage_sql", "wasted_rows", "wasted_sql"]
