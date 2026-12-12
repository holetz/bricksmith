"""Tiny pure-Python reference comparison over lists of dict rows (unit tests and small local data)."""

from __future__ import annotations

import decimal
import math
from collections import Counter
from typing import TYPE_CHECKING

from bricksmith.quality.coltypes import is_numeric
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
    sample_order,
)

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from bricksmith.quality.plan import ColumnPlan, ComparisonPlan, Tolerance


def _dec(value: object) -> decimal.Decimal:
    return decimal.Decimal(repr(value)) if isinstance(value, float) else decimal.Decimal(value)  # type: ignore[arg-type]


def values_equal(left: object, right: object, tolerance: Tolerance | None = None) -> bool:  # noqa: PLR0911 - one exit per rule
    """Null-safe equality: two nulls match, a null never matches a value, NaN equals NaN.

    With a tolerance, numbers match when ``|l - r| <= max(absolute, relative * max(|l|, |r|))``, evaluated in exact
    decimal arithmetic so the inclusive boundary does not depend on binary floating point.
    """
    if left is None or right is None:
        return left is None and right is None
    lnan = isinstance(left, float) and math.isnan(left)
    rnan = isinstance(right, float) and math.isnan(right)
    if lnan or rnan:
        return lnan and rnan
    if left == right:
        return True
    numeric = (int, float, decimal.Decimal)
    if tolerance is None or tolerance.exact:
        return False
    if (
        isinstance(left, bool)
        or isinstance(right, bool)
        or not isinstance(left, numeric)
        or not isinstance(right, numeric)
    ):
        return False
    if any(isinstance(v, float) and math.isinf(v) for v in (left, right)):
        return False
    a, b = _dec(left), _dec(right)
    allowed = max(_dec(tolerance.absolute), _dec(tolerance.relative) * max(abs(a), abs(b)))
    return abs(a - b) <= allowed


MAX_DECIMAL_DIGITS = 38
EXACT_CONTEXT = decimal.Context(prec=2000, traps=[decimal.Inexact, decimal.InvalidOperation, decimal.Overflow])


def absolute_deviation(left: object, right: object) -> decimal.Decimal | None:
    """Return the finite ``|left - right|`` of two numbers, or ``None`` when the pair is not eligible.

    Null, non-numeric, bool, NaN and infinite operands are not eligible. With a floating operand the deviation is
    the IEEE double difference (a non-finite result is not eligible); otherwise it is the exact decimal difference
    and an inexact one raises ``QualityError`` instead of rounding silently.
    """
    if not (_eligible(left) and _eligible(right)):
        return None
    if isinstance(left, float) or isinstance(right, float):
        try:
            diff = abs(float(left) - float(right))  # type: ignore[arg-type]
        except OverflowError:
            return None
        return decimal.Decimal(repr(diff)) if math.isfinite(diff) else None
    try:
        return EXACT_CONTEXT.abs(EXACT_CONTEXT.subtract(decimal.Decimal(left), decimal.Decimal(right)))  # type: ignore[arg-type]
    except decimal.DecimalException as exc:
        msg = f"deviation of {left!r} and {right!r} is outside the exact supported range"
        raise QualityError(msg) from exc


def signed_delta(left: object, right: object) -> str | None:
    """Return ``right - left`` as a plain decimal string, or ``None`` when the pair is not eligible.

    Eligibility follows :func:`absolute_deviation`: floating operands use the double difference (a non-finite result
    is ``None``), integers and decimals the exact decimal difference.
    """
    if not (_eligible(left) and _eligible(right)):
        return None
    if isinstance(left, float) or isinstance(right, float):
        try:
            diff = float(right) - float(left)  # type: ignore[arg-type]
        except OverflowError:
            return None
        return format_deviation(decimal.Decimal(repr(diff))) if math.isfinite(diff) else None
    return format_deviation(EXACT_CONTEXT.subtract(decimal.Decimal(right), decimal.Decimal(left)))  # type: ignore[arg-type]


def value_order(value: object) -> tuple[object, ...]:
    """Order cell values as Spark sorts ascending: nulls first, NaN last, everything else by value."""
    if value is None:
        return (0,)
    if isinstance(value, float) and math.isnan(value):
        return (2,)
    return (1, value)


def canonical_value(value: object) -> object:
    """Fold every NaN into one value and ``-0.0`` into ``0.0``, as Spark's grouping does."""
    if isinstance(value, float) and (math.isnan(value) or value == 0.0):
        return math.nan if math.isnan(value) else 0.0
    return value


def _sorted_keys(keys: list[tuple[object, ...]]) -> list[tuple[object, ...]]:
    try:
        return sorted(keys)
    except TypeError:
        return sorted(keys, key=repr)


def breakdown_row(left: object, right: object, count: int, keys: Sequence[Mapping[str, object]]) -> BreakdownRow:
    """Build one breakdown group; the delta is computed here so every engine renders it identically."""
    return BreakdownRow(left, right, signed_delta(left, right), count, tuple(keys))


class _Breakdown:
    """Every column's mismatches grouped by value pair, reduced to the most frequent groups at the end."""

    def __init__(self, limit: int | None) -> None:
        self.limit = limit
        self._groups: dict[str, dict[tuple[object, object], list[tuple[object, ...]]]] = {}

    def add(self, column: str, key: tuple[object, ...], left: object, right: object) -> None:
        if self.limit is None:
            return
        pair = (canonical_value(left), canonical_value(right))  # one shared NaN object, so dict lookup groups every NaN
        self._groups.setdefault(column, {}).setdefault(pair, []).append(key)

    def rows(self, keys: Sequence[str]) -> dict[str, tuple[BreakdownRow, ...]]:
        out: dict[str, tuple[BreakdownRow, ...]] = {}
        for column, groups in self._groups.items():
            ranked = sorted(groups.items(), key=lambda g: (-len(g[1]), value_order(g[0][0]), value_order(g[0][1])))
            out[column] = tuple(
                breakdown_row(
                    left,
                    right,
                    len(found),
                    [dict(zip(keys, k, strict=True)) for k in _sorted_keys(found)[:BREAKDOWN_SAMPLE_KEYS]],
                )
                for (left, right), found in ranked[: self.limit]
            )
        return out


def deviation_digits(deviation: decimal.Decimal) -> int:
    """Return the integer digits plus the fractional digits (trailing zeros dropped) of a finite deviation."""
    parts = deviation.normalize(EXACT_CONTEXT).as_tuple()
    exponent, digits = parts.exponent, len(parts.digits)
    if not isinstance(exponent, int) or deviation == 0:
        return 1
    return digits + exponent if exponent >= 0 else max(digits + exponent, 0) - exponent


def _eligible(value: object) -> bool:
    if isinstance(value, bool) or not isinstance(value, int | float | decimal.Decimal):
        return False
    return (
        math.isfinite(value)
        if isinstance(value, float)
        else not isinstance(value, decimal.Decimal) or value.is_finite()
    )


def _key(row: Mapping[str, object], keys: Sequence[str]) -> tuple[object, ...]:
    return tuple(canonical_value(row.get(k)) for k in keys)


def _stats(
    rows: Sequence[Mapping[str, object]], keys: Sequence[str]
) -> tuple[SideStats, dict[tuple[object, ...], Mapping[str, object]]]:
    counts: Counter[tuple[object, ...]] = Counter()
    first: dict[tuple[object, ...], Mapping[str, object]] = {}
    nulls = 0
    for row in rows:
        key = _key(row, keys)
        if any(v is None for v in key):
            nulls += 1
            continue
        counts[key] += 1
        first.setdefault(key, row)
    dups = [n for n in counts.values() if n > 1]
    return SideStats(len(rows), nulls, len(dups), sum(dups)), first


def compare_rows(  # noqa: PLR0913 - keyword-only report options
    left: Sequence[Mapping[str, object]],
    right: Sequence[Mapping[str, object]],
    plan: ComparisonPlan,
    *,
    sample_limit: int | None = None,
    numeric_severity: bool = False,
    breakdown_limit: int | None = None,
) -> ComparisonReport:
    """Compare two row lists under ``plan``. Samples are returned only for an explicit ``sample_limit``.

    With ``numeric_severity`` each numeric column reports its largest finite absolute deviation among mismatches, and
    mismatch samples are ordered by largest deviation (ties and ineligible pairs by key) instead of by key. With
    ``breakdown_limit`` each column's mismatches are grouped by ``(left, right)`` pair and the most frequent groups
    kept (see :meth:`ComparisonReport.column_breakdown`).
    """
    limit = check_sample_limit(sample_limit)
    groups = check_breakdown_limit(breakdown_limit)
    if not plan.executable:
        return ComparisonReport(plan, None, None, blocked_reasons(plan), sample_limit=limit, breakdown_limit=groups)
    lstats, lrows = _stats(left, plan.keys)
    rstats, rrows = _stats(right, plan.keys)
    reasons = invalid_reasons(lstats, rstats, plan)
    missing = sorted((k for k in lrows if k not in rrows), key=repr)
    extra = sorted((k for k in rrows if k not in lrows), key=repr)
    samples: dict[str, list[object]] = {}
    if limit is not None:
        samples["missing_in_right"] = [dict(zip(plan.keys, k, strict=True)) for k in missing[:limit]]
        samples["extra_in_right"] = [dict(zip(plan.keys, k, strict=True)) for k in extra[:limit]]
    base = {
        "plan": plan,
        "left": lstats,
        "right": rstats,
        "reasons": reasons,
        "missing_in_right": len(missing),
        "extra_in_right": len(extra),
        "sample_limit": limit,
        "numeric_severity": numeric_severity,
        "breakdown_limit": groups,
    }
    if reasons:
        return ComparisonReport(**base, samples=samples)  # type: ignore[arg-type]
    common = sorted((k for k in lrows if k in rrows), key=repr)
    tally = _Tally(limit, numeric_severity=numeric_severity)
    breakdown = _Breakdown(groups)
    mismatches = {c.name: 0 for c in plan.columns}
    differing = 0
    for key in common:
        bad = False
        for column in plan.columns:
            a, b = lrows[key].get(column.name), rrows[key].get(column.name)
            if not values_equal(a, b, column.tolerance):
                mismatches[column.name] += 1
                bad = True
                sample = {"key": dict(zip(plan.keys, key, strict=True)), "left": a, "right": b}
                tally.add(column, key, sample)
                breakdown.add(column.name, key, a, b)
        differing += bad
    samples.update(tally.samples())
    return ComparisonReport(
        **base,  # type: ignore[arg-type]
        matched_keys=len(common),
        rows_with_differences=differing,
        columns=tuple(ColumnResult(c.name, mismatches[c.name], tally.worst(c.name)) for c in plan.columns),
        samples=samples,
        breakdowns=breakdown.rows(plan.keys),
    )


_Entry = tuple[tuple[object, ...], dict[str, object]]


class _Tally:
    """Bounded mismatch samples per column, plus the largest deviation when severity is requested."""

    def __init__(self, limit: int | None, *, numeric_severity: bool) -> None:
        self.limit = limit
        self.severity = numeric_severity
        self._worst: dict[str, decimal.Decimal] = {}
        self._buckets: dict[str, list[_Entry]] = {}

    def add(self, column: ColumnPlan, key: tuple[object, ...], sample: dict[str, object]) -> None:
        ranked = self.severity and is_numeric(column.left_type) and is_numeric(column.right_type)
        if ranked:
            dev = absolute_deviation(sample["left"], sample["right"])
            exact = not isinstance(sample["left"], float) and not isinstance(sample["right"], float)
            if dev is not None and exact and deviation_digits(dev) > MAX_DECIMAL_DIGITS:
                msg = (
                    f"column {column.name!r}: the deviation of {sample['left']!r} and {sample['right']!r} needs more "
                    f"than {MAX_DECIMAL_DIGITS} digits to be exact"
                )
                raise QualityError(msg)
            if dev is not None and (column.name not in self._worst or dev > self._worst[column.name]):
                self._worst[column.name] = dev
            sample["abs_deviation"] = format_deviation(dev)
        if self.limit is None:
            return
        bucket = self._buckets.setdefault(column.name, [])
        if not ranked:
            if len(bucket) < self.limit:
                bucket.append((key, sample))
            return
        bucket.append((key, sample))
        if len(bucket) > 2 * self.limit:
            bucket[:] = _top(bucket, self.limit)

    def worst(self, name: str) -> str | None:
        return format_deviation(self._worst.get(name))

    def samples(self) -> dict[str, list[object]]:
        out: dict[str, list[object]] = {}
        for name, bucket in self._buckets.items():
            entries = _top(bucket, self.limit or 0) if "abs_deviation" in bucket[0][1] else bucket
            out[f"mismatch:{name}"] = [sample for _, sample in entries]
        return out


def _top(bucket: list[_Entry], limit: int) -> list[_Entry]:
    def order(item: _Entry, *, text: bool) -> tuple[bool, decimal.Decimal, tuple[object, ...]]:
        key = tuple(repr(v) for v in item[0]) if text else item[0]
        return sample_order(item[1]["abs_deviation"], key)  # type: ignore[arg-type]

    try:
        return sorted(bucket, key=lambda item: order(item, text=False))[:limit]
    except TypeError:
        return sorted(bucket, key=lambda item: order(item, text=True))[:limit]
