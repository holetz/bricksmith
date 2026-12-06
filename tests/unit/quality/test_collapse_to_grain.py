"""Collapsing a source to the target grain: max picks the wrong row, latest-by-timestamp the right one."""

from __future__ import annotations

import datetime as dt
from typing import TYPE_CHECKING

from bricksmith.quality import Check, run_check

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence


def _at(day: int, hour: int = 0) -> dt.datetime:
    return dt.datetime(2026, 1, day, hour, tzinfo=dt.UTC)


# Several versions per customer; the highest amount is not the latest row, and one tie shares a timestamp.
SOURCE: list[dict[str, object]] = [
    {"customer_id": 1, "amount": 900, "updated_at": _at(1), "version": 1},
    {"customer_id": 1, "amount": 100, "updated_at": _at(5), "version": 2},
    {"customer_id": 2, "amount": 50, "updated_at": _at(2), "version": 1},
    {"customer_id": 2, "amount": 70, "updated_at": _at(2), "version": 2},
    {"customer_id": 3, "amount": 10, "updated_at": _at(3), "version": 1},
]


def _collapse_max(rows: Sequence[Mapping[str, object]]) -> list[dict[str, object]]:
    """Wrong: the largest amount per key, whatever its age."""
    best: dict[object, dict[str, object]] = {}
    for row in rows:
        key = row["customer_id"]
        if key not in best or row["amount"] > best[key]["amount"]:  # type: ignore[operator]
            best[key] = dict(row)
    return list(best.values())


def _collapse_latest(rows: Sequence[Mapping[str, object]]) -> list[dict[str, object]]:
    """Right: the newest timestamp per key, with a deterministic tie-breaker (the higher version)."""
    best: dict[object, dict[str, object]] = {}
    for row in rows:
        key = row["customer_id"]
        rank = (row["updated_at"], row["version"])
        if key not in best or rank > (best[key]["updated_at"], best[key]["version"]):  # type: ignore[operator]
            best[key] = dict(row)
    return list(best.values())


def _amounts(rows: Sequence[Mapping[str, object]]) -> dict[object, object]:
    return {row["customer_id"]: row["amount"] for row in rows}


def test_source_is_not_at_the_target_grain() -> None:
    result = run_check(Check.grain("customer_id"), SOURCE)
    assert result.status == "failed"
    assert result.observed["duplicate_groups"] == 2


def test_max_picks_the_wrong_row_and_latest_the_right_one() -> None:
    assert _amounts(_collapse_max(SOURCE))[1] == 900  # stale value wins under max
    assert _amounts(_collapse_latest(SOURCE)) == {1: 100, 2: 70, 3: 10}


def test_tie_breaker_makes_the_collapse_independent_of_row_order() -> None:
    assert _amounts(_collapse_latest(list(reversed(SOURCE)))) == _amounts(_collapse_latest(SOURCE))


def test_collapsed_rows_pass_the_grain_check() -> None:
    assert run_check(Check.grain("customer_id"), _collapse_latest(SOURCE)).status == "passed"
