"""The cost report: list-price spend of a window by attribution, SKU or day, as text, JSON and self-contained HTML.

The rows are those of :mod:`bricksmith.costs.collect`. Money is the list price in the currency carrying the most of it;
another currency is reported apart and never added, and usage with no list price is counted under ``unpriced``.
The HTML goes through :mod:`bricksmith.reports`, so its columns are bound to a registry built here for the cost table.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date, timedelta
from typing import TYPE_CHECKING, Any

from bricksmith.costs.checks import day_of, main_currency, unpriced_of
from bricksmith.errors import ValidationError

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

#: What a report can group by, and the row column each grouping reads.
GROUPS = {"attribution": "attribution", "sku": "sku_name", "day": "usage_date"}
#: The sensitivity the cost columns are registered with: a billed amount is internal, not personal.
SENSITIVITY = "internal"
_COLUMNS = ("attribution", "sku_name", "usage_date", "list_cost", "quantity")


def _num(value: object) -> float:
    try:
        return float(value) if value is not None and value != "" else 0.0  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0.0


def build(
    rows: Sequence[Mapping[str, Any]], *, as_of: date, window_days: int = 30, by: str = "attribution"
) -> dict[str, Any]:
    """Return the report of the ``window_days`` ending ``as_of``, grouped by ``attribution``, ``sku`` or ``day``."""
    if by not in GROUPS:
        msg = f"costs report: --by must be one of {', '.join(GROUPS)}, got {by!r}"
        raise ValidationError(msg)
    start = as_of - timedelta(days=window_days - 1)
    kept = [r for r in rows if (d := day_of(r.get("usage_date"))) is not None and start <= d <= as_of]
    currency = main_currency(kept)
    cost: dict[str, float] = defaultdict(float)
    quantity: dict[str, float] = defaultdict(float)
    other: dict[str, float] = defaultdict(float)
    unpriced = 0.0
    for row in kept:
        day = day_of(row["usage_date"])
        key = day.isoformat() if by == "day" and day else str(row.get(GROUPS[by]) or "unknown")
        quantity[key] += _num(row.get("quantity"))
        unpriced += unpriced_of(row)
        if not row.get("currency"):
            continue
        if str(row["currency"]) == currency:
            cost[key] += _num(row.get("list_cost"))
        else:
            other[str(row["currency"])] += _num(row.get("list_cost"))
    total = sum(cost.values())
    keys = sorted(quantity) if by == "day" else sorted(quantity, key=lambda k: (-cost[k], k))
    lines = [
        {
            "key": key,
            "list_cost": round(cost[key], 4),
            "quantity": round(quantity[key], 4),
            "share": round(cost[key] / total, 4) if total else 0.0,
        }
        for key in keys
    ]
    return {
        "as_of": as_of.isoformat(),
        "by": by,
        "currency": currency,
        "other_currencies": {c: round(v, 4) for c, v in sorted(other.items())},
        "rows": lines,
        "since": start.isoformat(),
        "total_list_cost": round(total, 4),
        "unpriced_quantity": round(unpriced, 4),
        "window_days": window_days,
    }


def to_text(report: Mapping[str, Any]) -> str:
    """Return the report as an aligned text table."""
    head = (
        f"costs by {report['by']}, {report['since']} to {report['as_of']} "
        f"({report['window_days']} days, {report['currency'] or 'no priced usage'}, list price)"
    )
    width = max((len(r["key"]) for r in report["rows"]), default=3)
    lines = [head, f"{report['by']:<{width}}  {'list_cost':>12}  {'share':>6}  {'quantity':>12}"]
    lines += [
        f"{r['key']:<{width}}  {r['list_cost']:>12.2f}  {r['share']:>6.1%}  {r['quantity']:>12.2f}"
        for r in report["rows"]
    ]
    lines.append(f"{'total':<{width}}  {report['total_list_cost']:>12.2f}")
    if report["unpriced_quantity"]:
        lines.append(f"unpriced quantity (no list price): {report['unpriced_quantity']:g}")
    if report["other_currencies"]:
        apart = ", ".join(f"{c} {v:g}" for c, v in report["other_currencies"].items())
        lines.append(f"reported apart, never added: {apart}")
    return "\n".join(lines)


def write_html(path: Path | str, report: Mapping[str, Any], *, table: str = "") -> Path:
    """Write the self-contained HTML report to ``path`` through the report builder and return the path.

    ``table`` is the cost table the rows came from; a name that is not ``catalog.schema.table`` is registered under
    ``project.costs`` so the registry accepts it.
    """
    from bricksmith.registry.model import parse_registry  # noqa: PLC0415 - loaded where used
    from bricksmith.reports import Chart, Column, Report, Series, Table, write_report  # noqa: PLC0415

    table = table if table.count(".") == 2 else f"project.costs.{table.replace('.', '_') or 'usage'}"  # noqa: PLR2004 - three parts
    registry = parse_registry({
        "version": 1,
        "columns": [{"name": name, "type": "string", "sensitivity": SENSITIVITY} for name in _COLUMNS],
        "tables": {table: {"columns": {name: {} for name in _COLUMNS}}},
    })  # fmt: skip
    key_source = f"{table}.{GROUPS['sku'] if report['by'] == 'sku' else GROUPS[report['by']]}"
    cost_source, share_source = f"{table}.list_cost", f"{table}.list_cost"
    rows = tuple((r["key"], r["list_cost"], f"{r['share']:.1%}", r["quantity"]) for r in report["rows"])
    title = f"Cost by {report['by']}, {report['since']} to {report['as_of']} ({report['currency'] or 'unpriced'})"
    blocks: list[Any] = [
        Table(
            title,
            (
                Column(report["by"], (key_source,)),
                Column("list_cost", (cost_source,)),
                Column("share", (share_source,)),
                Column("quantity", (f"{table}.quantity",)),
            ),
            rows,
        )
    ]
    if report["rows"]:
        blocks.append(
            Chart(
                f"List cost by {report['by']}",
                "line" if report["by"] == "day" else "bar",
                tuple(r["key"] for r in report["rows"]),
                (Series("list_cost", tuple(r["list_cost"] for r in report["rows"]), (cost_source,)),),
                (key_source,),
            )
        )
    return write_report(path, Report("Project cost report", tuple(blocks)), registry)


__all__ = ["GROUPS", "SENSITIVITY", "build", "to_text", "write_html"]
