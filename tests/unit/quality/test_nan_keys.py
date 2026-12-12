"""Two NaN keys are one key in the pure-Python engine, as Spark groups them."""

from __future__ import annotations

import math

from bricksmith.quality import Check, compare_rows, plan_comparison, run_check

SCHEMA = {"id": "double", "v": "int"}


def test_grain_groups_nan_keys() -> None:
    rows = [{"id": math.nan, "v": 1}, {"id": float("nan"), "v": 2}, {"id": 1.0, "v": 3}]
    result = run_check(Check.grain("id"), rows)
    assert result.observed["duplicate_groups"] == 1
    assert result.observed["duplicate_rows"] == 2


def test_cardinality_matches_nan_keys() -> None:
    result = run_check(
        Check.cardinality("id", expect="many_to_one", require_match=True),
        [{"id": float("nan")}, {"id": float("nan")}],
        [{"id": float("nan")}],
    )
    assert result.observed["unmatched_rows"] == 0
    assert result.observed["other_invalid_groups"] == 0


def test_compare_rows_pairs_nan_keys() -> None:
    plan = plan_comparison(SCHEMA, SCHEMA, ["id"])
    report = compare_rows([{"id": float("nan"), "v": 1}], [{"id": float("nan"), "v": 2}], plan)
    assert report.matched_keys == 1
    assert report.missing_in_right == 0
    assert report.extra_in_right == 0
    assert report.rows_with_differences == 1
