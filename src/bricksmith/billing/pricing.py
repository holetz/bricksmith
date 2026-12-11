"""The priced-usage join: billable usage with the list price in force, written once.

A price row is per SKU, cloud and usage unit and valid over an interval, so the join matches all three keys and the
interval. Identifiers (the aliases, the optional bound's parameter) are validated plain names and every value travels as
a named parameter, never as statement text.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from bricksmith.billing import tables

_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


@dataclass(frozen=True)
class PricedUsage:
    """The parts of a priced-usage statement: the ``FROM`` clause and the two aggregates over it.

    ``money`` is the list cost of the priced rows (null when no row has a price) and ``unpriced`` the quantity of the
    rows with no price in force, which stays visible instead of counting as free.
    """

    from_clause: str
    money: str
    unpriced: str


def _checked(kind: str, value: str) -> str:
    if not _NAME.match(value):
        msg = f"billing: {kind} {value!r} is not a plain name"
        raise ValueError(msg)
    return value


def priced_usage(usage_alias: str = "u", price_alias: str = "p", since_param: str | None = None) -> PricedUsage:
    """Return the priced-usage fragment with ``usage_alias`` and ``price_alias`` as the table aliases.

    ``since_param`` names a timestamp parameter that prunes the price rows ended before it (``:since`` by name); it
    never changes which price a usage row matches.
    """
    u, p = _checked("alias", usage_alias), _checked("alias", price_alias)
    from_clause = (
        f"FROM {tables.USAGE} AS {u} LEFT JOIN {tables.LIST_PRICES} AS {p} "
        f"ON {u}.sku_name = {p}.sku_name AND {u}.cloud = {p}.cloud AND {u}.usage_unit = {p}.usage_unit "
        f"AND {u}.usage_start_time >= {p}.price_start_time "
        f"AND ({p}.price_end_time IS NULL OR {u}.usage_start_time < {p}.price_end_time)"
    )
    if since_param is not None:
        bound = _checked("parameter", since_param)
        from_clause += f" AND ({p}.price_end_time IS NULL OR {p}.price_end_time > CAST(:{bound} AS TIMESTAMP))"
    return PricedUsage(
        from_clause=from_clause,
        money=f"SUM({u}.usage_quantity * CAST({p}.pricing.default AS DOUBLE))",
        unpriced=f"SUM(CASE WHEN {p}.pricing.default IS NULL THEN {u}.usage_quantity ELSE 0 END)",
    )


__all__ = ["PricedUsage", "priced_usage"]
