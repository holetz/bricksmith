"""Comparison on Spark DataFrames: every count is computed remotely and only bounded results are collected."""

from __future__ import annotations

import decimal
import re
from typing import TYPE_CHECKING, Any

from bricksmith.quality.coltypes import is_numeric, normalize
from bricksmith.quality.errors import QualityError
from bricksmith.quality.report import (
    BREAKDOWN_SAMPLE_KEYS,
    BreakdownRow,
    ColumnResult,
    ComparisonReport,
    SideStats,
    blocked_reasons,
    check_breakdown_limit,
    check_sample_limit,
    format_deviation,
    invalid_reasons,
)
from bricksmith.quality.rows import EXACT_CONTEXT, MAX_DECIMAL_DIGITS, breakdown_row, canonical_value

if TYPE_CHECKING:
    from bricksmith.quality.plan import ColumnPlan, ComparisonPlan, Tolerance


def _functions() -> Any:  # noqa: ANN401
    from pyspark.sql import functions  # noqa: PLC0415 - heavy import only where Spark is used  # pyright: ignore[reportMissingImports]

    return functions


def match_expression(left: Any, right: Any, tolerance: Tolerance) -> Any:  # noqa: ANN401
    """Return the null-safe match condition of two Spark columns under ``tolerance`` (inclusive boundary).

    Tolerant comparison is evaluated in double precision, so tolerances at an exact boundary are only
    reliable when the operands are exactly representable; the pure-Python reference uses exact decimals.
    """
    f = _functions()
    exact = left.eqNullSafe(right)
    if tolerance.exact:
        return exact
    a, b = left.cast("double"), right.cast("double")
    allowed = f.greatest(
        f.lit(float(tolerance.absolute)), f.lit(float(tolerance.relative)) * f.greatest(f.abs(a), f.abs(b))
    )
    return exact | (a.isNotNull() & b.isNotNull() & (f.abs(a - b) <= allowed))


def _side_stats(frame: Any, keys: tuple[str, ...]) -> SideStats:  # noqa: ANN401
    f = _functions()
    any_null = _any_null(keys)
    total = frame.agg(
        f.count(f.lit(1)).alias("rows"), f.sum(f.when(any_null, 1).otherwise(0)).alias("nulls")
    ).collect()[0]
    valid = frame.where(~any_null)
    dups = valid.groupBy(*keys).count().where(f.col("count") > 1).agg(f.count(f.lit(1)), f.sum("count")).collect()[0]
    return SideStats(int(total["rows"]), int(total["nulls"] or 0), int(dups[0] or 0), int(dups[1] or 0))


def _prefixed(frame: Any, plan: ComparisonPlan, prefix: str) -> Any:  # noqa: ANN401
    f = _functions()
    selected = [f.col(k) for k in plan.keys]
    selected += [f.col(c.name).alias(f"{prefix}{i}") for i, c in enumerate(plan.columns)]
    return frame.select(*selected)


def _mismatch(index: int, column: ColumnPlan, joined: Any) -> Any:  # noqa: ANN401
    return ~match_expression(joined[f"l_{index}"], joined[f"r_{index}"], column.tolerance)


_FLOATING = ("float", "double", "real")
_INTEGRAL_DIGITS = {
    "tinyint": 3,
    "byte": 3,
    "smallint": 5,
    "short": 5,
    "int": 10,
    "integer": 10,
    "bigint": 19,
    "long": 19,
}
_DECIMAL = re.compile(r"(?:decimal|numeric|dec)\s*(?:\(\s*(\d+)\s*(?:,\s*(\d+)\s*)?\))?$")
_LIMIT = decimal.Decimal(10**MAX_DECIMAL_DIGITS - 1)


def _precision_scale(type_name: str) -> tuple[int, int] | None:
    name = normalize(type_name)
    if name in _INTEGRAL_DIGITS:
        return _INTEGRAL_DIGITS[name], 0
    found = _DECIMAL.match(name)
    if not found:
        return None
    return int(found.group(1) or 10), int(found.group(2) or 0)


def _is_floating(column: ColumnPlan) -> bool:
    return any(normalize(t).split("(", 1)[0] in _FLOATING for t in (column.left_type, column.right_type))


def _narrow_target(column: ColumnPlan) -> str | None:
    """Return the decimal type both sides are cast to when the subtraction fits 38 digits, else ``None``."""
    left, right = _precision_scale(column.left_type), _precision_scale(column.right_type)
    if left is None or right is None:
        return None
    scale = max(left[1], right[1])
    digits = max(left[0] - left[1], right[0] - right[1]) + scale
    return f"decimal({digits},{scale})" if digits + 1 <= MAX_DECIMAL_DIGITS else None


_LIMB = 19  # a fraction of up to 38 digits is held as two exact 19-digit integer limbs (units of 1e-19 and 1e-38)
_BASE = decimal.Decimal(10**_LIMB)


def _split(value: Any, type_name: str) -> tuple[Any, Any, Any]:  # noqa: ANN401
    """Split an exact decimal into its truncated integer part and two signed 19-digit fraction limbs (all exact)."""
    f = _functions()
    parsed = _precision_scale(type_name)
    if parsed is not None:
        value = value.cast(f"decimal({parsed[0]},{parsed[1]})")
    # The sign is read from the text: Spark compares a high-scale decimal with a literal at a reduced scale, so
    # ``value < 0`` is false for -1e-38.
    negative = value.cast("string").startswith("-")
    whole = f.when(negative, f.ceil(value)).otherwise(f.floor(value)).cast(f"decimal({MAX_DECIMAL_DIGITS},0)")
    fraction = value % f.lit(decimal.Decimal(1))
    digits = f.rpad(f.regexp_extract(fraction.cast("string"), r"\.(\d+)$", 1), 2 * _LIMB, "0")
    high = f.substring(digits, 1, _LIMB).cast(f"decimal({_LIMB},0)")
    low = f.substring(digits, _LIMB + 1, _LIMB).cast(f"decimal({_LIMB},0)")
    zero = f.lit(0).cast("decimal(1,0)")
    return whole, f.when(negative, zero - high).otherwise(high), f.when(negative, zero - low).otherwise(low)


def _abs(value: Any) -> Any:  # noqa: ANN401
    """Return ``|value|`` without Spark's ``abs``, which overflows on a negative 38-digit decimal."""
    return _functions().when(value < 0, _functions().lit(0).cast("decimal(1,0)") - value).otherwise(value)


def _then(state: Any, step: Any) -> Any:  # noqa: ANN401
    """Bind ``state`` once and return ``step(state)``, so a stage's inputs are never copied into the plan tree."""
    f = _functions()
    return f.transform(f.array(state), step)[0]


def _stage_subtract(state: Any) -> Any:  # noqa: ANN401
    """Subtract integer parts and fraction limbs; clamp the integer operands that could not be subtracted."""
    f = _functions()
    li, ri = state["li"], state["ri"]
    top = f.lit(_LIMIT)
    opposite = ((li > 0) & (ri < 0)) | ((li < 0) & (ri > 0))
    big = opposite & (_abs(li) > top - _abs(ri))
    zero = f.lit(0).cast(f"decimal({MAX_DECIMAL_DIGITS},0)")
    width = f"decimal({_LIMB + 3},0)"
    return f.struct(
        big.alias("big"),
        (li - f.when(big, zero).otherwise(ri)).alias("whole"),  # clamped, never branched, so nothing overflows
        (state["lh"] - state["rh"]).cast(width).alias("high"),
        (state["ll"] - state["rl"]).cast(width).alias("low"),
    )


def _stage_carry(state: Any) -> Any:  # noqa: ANN401
    """Normalize the low limb, give both limbs one sign, and move a whole unit of fraction to the integer part."""
    f = _functions()
    base = f.lit(_BASE).cast(f"decimal({_LIMB + 3},0)")
    one = f.lit(1).cast("decimal(1,0)")
    high, low = state["high"], state["low"]
    high = f.when(low >= base, high + one).when(low <= -base, high - one).otherwise(high)
    low = f.when(low >= base, low - base).when(low <= -base, low + base).otherwise(low)
    high, low = (
        f.when((high > 0) & (low < 0), high - one).when((high < 0) & (low > 0), high + one).otherwise(high),
        f.when((high > 0) & (low < 0), low + base).when((high < 0) & (low > 0), low - base).otherwise(low),
    )
    carry = f.when(high >= base, one).when(high <= -base, -one).otherwise(0).cast("decimal(1,0)")
    return f.struct(
        state["big"].alias("big"),
        state["whole"].alias("whole"),
        (high - carry * base).alias("high"),
        low.alias("low"),
        carry.alias("carry"),
    )


def _stage_borrow(state: Any) -> Any:  # noqa: ANN401
    """Apply the carry, then borrow so the integer part and the fraction share a sign; flag 38-digit overflow."""
    f = _functions()
    top = f.lit(_LIMIT)
    base = f.lit(_BASE).cast(f"decimal({_LIMB + 3},0)")
    one = f.lit(1).cast("decimal(1,0)")
    zero = f.lit(0).cast(f"decimal({MAX_DECIMAL_DIGITS},0)")
    whole, high, low, carry = state["whole"], state["high"], state["low"], state["carry"]
    carried_over = (_abs(whole) == top) & (((carry > 0) & (whole > 0)) | ((carry < 0) & (whole < 0)))
    safe_whole = f.when(carried_over, zero).otherwise(whole) + carry
    direction = f.when((high > 0) | (low > 0), 1).when((high < 0) | (low < 0), -1).otherwise(0)
    borrow = (
        f.when((safe_whole > 0) & (direction < 0), 1).when((safe_whole < 0) & (direction > 0), -1).otherwise(0)
    ).cast("decimal(1,0)")
    high_abs, low_abs = _abs(high), _abs(low)
    complement_low = f.when(low_abs > 0, base - low_abs).otherwise(low_abs)
    complement_high = base - high_abs - f.when(low_abs > 0, one).otherwise(0)
    return f.struct(
        (state["big"] | carried_over).alias("unsafe"),
        _abs(safe_whole - borrow).alias("whole"),
        f.when(borrow != 0, complement_high).otherwise(high_abs).cast(f"decimal({_LIMB},0)").alias("high"),
        f.when(borrow != 0, complement_low).otherwise(low_abs).cast(f"decimal({_LIMB},0)").alias("low"),
    )


def _wide(index: int, column: ColumnPlan, joined: Any) -> tuple[Any, Any]:  # noqa: ANN401
    """Return ``(deviation struct, overflow flag)`` for a pair whose exact subtraction may need more than 38 digits.

    Each operand is split into an integer part and a fraction of two 19-digit integer limbs; the parts are subtracted
    separately and carried so both share a sign, so no Spark operation ever exceeds 38 digits (precision-loss rules
    never apply, for any scale up to 38). The deviation is the struct ``(integer part, high limb, low limb)``, which
    orders correctly for ``max`` and ``desc``; the flag is true when the exact deviation needs more than 38 digits.
    The stages are bound with ``transform`` so each reads its inputs once and the plan stays linear in size.
    """
    f = _functions()
    (li, lh, ll), (ri, rh, rl) = (
        _split(joined[f"l_{index}"], column.left_type),
        _split(joined[f"r_{index}"], column.right_type),
    )
    operands = f.struct(li.alias("li"), lh.alias("lh"), ll.alias("ll"), ri.alias("ri"), rh.alias("rh"), rl.alias("rl"))
    state = _then(_then(_then(operands, _stage_subtract), _stage_carry), _stage_borrow)
    whole, high, low = state["whole"], state["high"], state["low"]
    int_digits = f.when(whole == 0, 0).otherwise(f.length(whole.cast("string")))
    padded = f.concat(f.lpad(high.cast("string"), _LIMB, "0"), f.lpad(low.cast("string"), _LIMB, "0"))
    frac_digits = f.length(f.regexp_replace(padded, "0+$", ""))
    over = state["unsafe"] | (int_digits + frac_digits > MAX_DECIMAL_DIGITS)
    return f.struct(whole.alias("whole"), high.alias("high"), low.alias("low")), over


def deviation_expression(index: int, column: ColumnPlan, joined: Any) -> Any:  # noqa: ANN401
    """Return the absolute deviation of a numeric column's pair, null when the pair is not eligible.

    Floating columns use the double difference (non-finite results are null). Exact columns subtract in a decimal wide
    enough for the result; when that needs more than 38 digits (``decimal(38,s)`` or an unparsed type) the deviation
    is a ``(integer part, high limb, low limb)`` struct instead, and ``overflow_expression`` flags the rows that
    cannot be exact.
    """
    f = _functions()
    left, right = joined[f"l_{index}"], joined[f"r_{index}"]
    if _is_floating(column):
        dev = f.abs(left.cast("double") - right.cast("double"))
        return f.when(dev.isNotNull() & ~f.isnan(dev) & (dev < f.lit(float("inf"))), dev)
    target = _narrow_target(column)
    if target is None:
        struct, over = _wide(index, column, joined)
        return f.when(~over, struct)
    return f.abs(left.cast(target) - right.cast(target))


def overflow_expression(index: int, column: ColumnPlan, joined: Any) -> Any | None:  # noqa: ANN401
    """Return the per-row flag for a deviation that needs more than 38 digits, or ``None`` when it always fits."""
    if _is_floating(column) or _narrow_target(column) is not None:
        return None
    return _wide(index, column, joined)[1]


def _key_rows(frame: Any, plan: ComparisonPlan, limit: int) -> list[object]:  # noqa: ANN401
    return [row.asDict() for row in frame.select(*plan.keys).limit(limit).collect()]


def compare_frames(  # noqa: PLR0913 - keyword-only report options
    left: Any,  # noqa: ANN401
    right: Any,  # noqa: ANN401
    plan: ComparisonPlan,
    *,
    sample_limit: int | None = None,
    numeric_severity: bool = False,
    breakdown_limit: int | None = None,
) -> ComparisonReport:
    """Compare two Spark DataFrames under ``plan`` without collecting them.

    Duplicate or null keys on either side make the report ``invalid`` and skip value comparison. Without an
    explicit ``sample_limit`` nothing but counts is returned; with one, at most that many rows per category.
    ``numeric_severity`` adds each numeric column's largest finite absolute deviation (one more aggregate) and orders
    its mismatch samples by it, largest first, then by key. ``breakdown_limit`` groups each column's mismatches by
    value pair remotely and collects at most that many groups and three keys per group.
    """
    f = _functions()
    limit = check_sample_limit(sample_limit)
    groups = check_breakdown_limit(breakdown_limit)
    if not plan.executable:
        return ComparisonReport(plan, None, None, blocked_reasons(plan), sample_limit=limit, breakdown_limit=groups)
    lstats, rstats = _side_stats(left, plan.keys), _side_stats(right, plan.keys)
    reasons = invalid_reasons(lstats, rstats, plan)
    lkeys = left.select(*plan.keys).where(~_any_null(plan.keys)).distinct()
    rkeys = right.select(*plan.keys).where(~_any_null(plan.keys)).distinct()
    only_left = lkeys.join(rkeys, list(plan.keys), "left_anti")
    only_right = rkeys.join(lkeys, list(plan.keys), "left_anti")
    samples: dict[str, list[object]] = {}
    counts = [only_left.count(), only_right.count()]
    if limit is not None:
        samples["missing_in_right"] = _key_rows(only_left.orderBy(*plan.keys), plan, limit)
        samples["extra_in_right"] = _key_rows(only_right.orderBy(*plan.keys), plan, limit)
    base: dict[str, Any] = {
        "plan": plan,
        "left": lstats,
        "right": rstats,
        "reasons": reasons,
        "missing_in_right": counts[0],
        "extra_in_right": counts[1],
        "sample_limit": limit,
        "numeric_severity": numeric_severity,
        "breakdown_limit": groups,
    }
    if reasons:
        return ComparisonReport(**base, samples=samples)
    l_named = _prefixed(left, plan, "l_")
    r_named = _prefixed(right, plan, "r_")
    joined = l_named.join(r_named, list(plan.keys), "inner")
    flags = [_mismatch(i, c, joined) for i, c in enumerate(plan.columns)]
    any_diff = _const(value=False)
    for flag in flags:
        any_diff = any_diff | flag
    aggregates = [f.count(f.lit(1)).alias("matched"), f.sum(f.when(any_diff, 1).otherwise(0)).alias("differing")]
    aggregates += [f.sum(f.when(flag, 1).otherwise(0)).alias(f"c{i}") for i, flag in enumerate(flags)]
    devs = _deviations(plan, joined, flags) if numeric_severity else {}
    aggregates += [f.max(dev).alias(f"d{i}") for i, dev in devs.items()]
    overs = _overflows(plan, joined, flags) if numeric_severity else {}
    aggregates += [f.max(f.when(over, 1)).alias(f"o{i}") for i, over in overs.items()]
    row = joined.agg(*aggregates).collect()[0]
    _raise_on_overflow(plan, row, overs)
    results = tuple(
        ColumnResult(c.name, int(row[f"c{i}"] or 0), format_deviation(_as_decimal(row[f"d{i}"])) if i in devs else None)
        for i, c in enumerate(plan.columns)
    )
    if limit is not None:
        for i, (column, flag) in enumerate(zip(plan.columns, flags, strict=True)):
            chosen = [*plan.keys, f.col(f"l_{i}").alias("left"), f.col(f"r_{i}").alias("right")]
            order = [f.col(k) for k in plan.keys]
            if i in devs:
                chosen.append(devs[i].alias("abs_deviation"))
                order = [f.col("abs_deviation").desc_nulls_last(), *order]
            bad = joined.where(flag).select(*chosen)
            found = bad.orderBy(*order).limit(limit).collect()
            if found:
                samples[f"mismatch:{column.name}"] = [_sample(r, plan, severity=i in devs) for r in found]
    return ComparisonReport(
        **base,
        matched_keys=int(row["matched"]),
        rows_with_differences=int(row["differing"] or 0),
        columns=results,
        samples=samples,
        breakdowns=_breakdowns(joined, flags, results, plan, groups),
    )


def _breakdowns(
    joined: Any,  # noqa: ANN401
    flags: list[Any],
    results: tuple[ColumnResult, ...],
    plan: ComparisonPlan,
    limit: int | None,
) -> dict[str, tuple[BreakdownRow, ...]]:
    if limit is None:
        return {}
    return {
        result.name: _breakdown(joined.where(flag), i, plan, limit)
        for i, (result, flag) in enumerate(zip(results, flags, strict=True))
        if result.mismatches
    }


_LEFT, _RIGHT, _RANK = "__breakdown_left", "__breakdown_right", "__breakdown_rank"


def _breakdown(bad: Any, index: int, plan: ComparisonPlan, limit: int) -> tuple[BreakdownRow, ...]:  # noqa: ANN401
    """Group one column's mismatching rows by value pair remotely; collect the top groups and a few keys of each."""
    f = _functions()
    from pyspark.sql import Window  # noqa: PLC0415  # pyright: ignore[reportMissingImports]

    pairs = bad.select(*plan.keys, f.col(f"l_{index}").alias(_LEFT), f.col(f"r_{index}").alias(_RIGHT))
    top = (
        pairs.groupBy(_LEFT, _RIGHT)
        .count()
        .orderBy(f.col("count").desc(), f.col(_LEFT).asc_nulls_first(), f.col(_RIGHT).asc_nulls_first())
        .limit(limit)
    )
    found = top.collect()
    window = Window.partitionBy(_LEFT, _RIGHT).orderBy(*plan.keys)
    ranked = pairs.withColumn(_RANK, f.row_number().over(window)).where(f.col(_RANK) <= BREAKDOWN_SAMPLE_KEYS)
    chosen = top.select(f.col(_LEFT).alias("__top_left"), f.col(_RIGHT).alias("__top_right"))
    matched = ranked.join(
        chosen,
        ranked[_LEFT].eqNullSafe(chosen["__top_left"]) & ranked[_RIGHT].eqNullSafe(chosen["__top_right"]),
    )
    keys: dict[tuple[object, object], list[tuple[object, ...]]] = {}
    for r in matched.select(*plan.keys, _LEFT, _RIGHT, _RANK).orderBy(_RANK).collect():
        pair = (canonical_value(r[_LEFT]), canonical_value(r[_RIGHT]))
        keys.setdefault(pair, []).append(tuple(r[k] for k in plan.keys))
    return tuple(
        breakdown_row(
            g[_LEFT],
            g[_RIGHT],
            int(g["count"]),
            [
                dict(zip(plan.keys, k, strict=True))
                for k in keys.get((canonical_value(g[_LEFT]), canonical_value(g[_RIGHT])), [])
            ],
        )
        for g in found
    )


def _deviations(plan: ComparisonPlan, joined: Any, flags: list[Any]) -> dict[int, Any]:  # noqa: ANN401
    f = _functions()
    return {
        i: f.when(flag, deviation_expression(i, c, joined))
        for i, (c, flag) in enumerate(zip(plan.columns, flags, strict=True))
        if is_numeric(c.left_type) and is_numeric(c.right_type)
    }


def _raise_on_overflow(plan: ComparisonPlan, row: Any, overs: dict[int, Any]) -> None:  # noqa: ANN401
    for i in overs:
        if row[f"o{i}"]:
            msg = f"column {plan.columns[i].name!r}: a row's deviation needs more than {MAX_DECIMAL_DIGITS} digits"
            raise QualityError(msg)


def _overflows(plan: ComparisonPlan, joined: Any, flags: list[Any]) -> dict[int, Any]:  # noqa: ANN401
    found = {
        i: overflow_expression(i, c, joined)
        for i, c in enumerate(plan.columns)
        if is_numeric(c.left_type) and is_numeric(c.right_type)
    }
    return {i: flag & flags[i] for i, flag in found.items() if flag is not None}


def _as_decimal(value: object) -> decimal.Decimal | None:
    if value is None:
        return None
    if isinstance(value, tuple):  # the (integer part, high limb, low limb) struct of a wide deviation
        whole, high, low = (decimal.Decimal(part) for part in value)
        fraction = EXACT_CONTEXT.add(EXACT_CONTEXT.scaleb(high, -_LIMB), EXACT_CONTEXT.scaleb(low, -2 * _LIMB))
        return EXACT_CONTEXT.add(whole, fraction)
    return decimal.Decimal(repr(value)) if isinstance(value, float) else decimal.Decimal(value)  # type: ignore[arg-type]


def _sample(found: Any, plan: ComparisonPlan, *, severity: bool) -> dict[str, object]:  # noqa: ANN401
    sample: dict[str, object] = {
        "key": {k: found[k] for k in plan.keys},
        "left": found["left"],
        "right": found["right"],
    }
    if severity:
        sample["abs_deviation"] = format_deviation(_as_decimal(found["abs_deviation"]))
    return sample


def _any_null(keys: tuple[str, ...]) -> Any:  # noqa: ANN401
    f = _functions()
    expr = _const(value=False)
    for key in keys:
        expr = expr | f.col(key).isNull()
    return expr


def _const(*, value: object) -> Any:  # noqa: ANN401
    return _functions().lit(value)
