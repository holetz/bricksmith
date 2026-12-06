"""Comparison planning and the pure reference comparison, with hand-calculated expectations."""
# ruff: noqa: PT018 - dense assertions in synthetic tests

from __future__ import annotations

import decimal
import json
import math

import pytest

from bricksmith.quality import (
    ComparisonPlan,
    ComparisonReport,
    QualityError,
    Tolerance,
    compare_rows,
    plan_comparison,
    values_equal,
)
from bricksmith.quality.rows import absolute_deviation, deviation_digits, signed_delta

SCHEMA = {"id": "int", "name": "string", "score": "double"}


def plan(**options: object) -> ComparisonPlan:
    return plan_comparison(SCHEMA, SCHEMA, ["id"], **options)  # type: ignore[arg-type]


LEFT = [
    {"id": 1, "name": "a", "score": 1.0},
    {"id": 2, "name": "b", "score": 2.0},
    {"id": 3, "name": "c", "score": None},
    {"id": 4, "name": None, "score": 4.0},
]
RIGHT = [
    {"id": 1, "name": "a", "score": 1.0},  # identical
    {"id": 2, "name": "B", "score": 2.5},  # name and score changed
    {"id": 3, "name": "c", "score": None},  # null equals null
    {"id": 5, "name": "e", "score": 5.0},  # extra; id 4 is missing
]


def test_changed_missing_and_extra_rows_have_hand_derived_counts() -> None:
    report = compare_rows(LEFT, RIGHT, plan())
    assert report.status == "different"
    assert (report.left.rows, report.right.rows) == (4, 4)  # type: ignore[union-attr]
    assert (report.missing_in_right, report.extra_in_right, report.matched_keys) == (1, 1, 3)
    assert report.rows_with_differences == 1
    assert {c.name: c.mismatches for c in report.columns} == {"name": 1, "score": 1}
    assert report.samples == {}  # nothing unless asked


def test_identical_and_empty_datasets() -> None:
    same = compare_rows(LEFT, list(reversed(LEFT)), plan())
    assert same.status == "identical" and same.matched_keys == 4
    both_empty = compare_rows([], [], plan())
    assert both_empty.status == "identical" and both_empty.matched_keys == 0
    one_empty = compare_rows([], RIGHT, plan())
    assert one_empty.status == "different" and one_empty.extra_in_right == 4
    assert compare_rows(LEFT, [], plan()).missing_in_right == 4


def test_null_safe_values() -> None:
    assert values_equal(None, None)
    assert not values_equal(None, 0)
    assert not values_equal("", None)
    assert values_equal(float("nan"), float("nan"))
    assert not values_equal(float("nan"), 1.0)
    assert not values_equal(float("inf"), 1.0, Tolerance(absolute=1e9))
    assert values_equal(float("inf"), float("inf"))


def test_duplicate_keys_never_give_a_one_to_one_result() -> None:
    dup = [*LEFT, {"id": 1, "name": "x", "score": 9.0}]
    report = compare_rows(dup, RIGHT, plan())
    assert report.status == "invalid"
    assert report.left.duplicate_key_groups == 1 and report.left.duplicate_key_rows == 2  # type: ignore[union-attr]
    assert report.matched_keys == 0 and report.columns == () and report.rows_with_differences == 0
    assert any("duplicate" in r for r in report.reasons)
    other_side = compare_rows(LEFT, [*RIGHT, RIGHT[0]], plan())
    assert other_side.status == "invalid" and other_side.right.duplicate_key_rows == 2  # type: ignore[union-attr]


def test_null_keys_invalidate() -> None:
    report = compare_rows([*LEFT, {"id": None, "name": "n", "score": 0.0}], RIGHT, plan())
    assert report.status == "invalid" and report.left.null_key_rows == 1  # type: ignore[union-attr]
    assert any("null key" in r for r in report.reasons)
    two = plan_comparison({"a": "int", "b": "int", "v": "int"}, {"a": "int", "b": "int", "v": "int"}, ["a", "b"])
    rows = [{"a": 1, "b": None, "v": 1}]
    assert compare_rows(rows, rows, two).status == "invalid"  # a partly null composite key is a null key


def test_composite_keys() -> None:
    two = plan_comparison({"a": "int", "b": "int", "v": "int"}, {"a": "int", "b": "int", "v": "int"}, ["a", "b"])
    left = [{"a": 1, "b": 1, "v": 1}, {"a": 1, "b": 2, "v": 2}]
    right = [{"a": 1, "b": 1, "v": 1}, {"a": 1, "b": 2, "v": 3}]
    report = compare_rows(left, right, two)
    assert report.status == "different" and report.matched_keys == 2 and report.rows_with_differences == 1


@pytest.mark.parametrize(
    ("left", "right", "tolerance", "expected"),
    [
        (1.0, 1.5, Tolerance(absolute=0.5), True),  # exactly at the absolute boundary
        (1.0, 1.5000001, Tolerance(absolute=0.5), False),  # just beyond
        (3, 4, Tolerance(relative=0.25), True),  # allowed = 0.25 * max(3, 4) = 1, difference 1
        (3, 4.0001, Tolerance(relative=0.25), False),  # allowed 1.000025, difference 1.0001
        (1.0, 1.4, Tolerance(absolute=0.1, relative=0.5), True),  # allowed = max(0.1, 0.7)
        (1.0, 1.0, Tolerance(), True),
        (1.0, 1.0000001, Tolerance(), False),  # zero tolerance is exact
        (0.1, 0.3, Tolerance(absolute=0.2), True),  # decimal arithmetic: exactly 0.2, not 0.19999999999999998
        ("a", "b", Tolerance(absolute=5), False),
        (True, 2, Tolerance(absolute=5), False),
    ],
)
def test_tolerance_boundaries_are_inclusive(left: object, right: object, tolerance: Tolerance, expected: bool) -> None:  # noqa: FBT001
    assert values_equal(left, right, tolerance) is expected
    assert values_equal(right, left, tolerance) is expected  # symmetric


def test_tolerance_is_validated() -> None:
    for bad in (-1.0, float("nan"), float("inf")):
        with pytest.raises(QualityError):
            Tolerance(absolute=bad)


def test_tolerance_applies_per_column_in_a_comparison() -> None:
    chosen = plan(tolerances={"score": Tolerance(absolute=0.5)})
    report = compare_rows(LEFT, RIGHT, chosen)
    assert {c.name: c.mismatches for c in report.columns} == {"name": 1, "score": 0}  # 2.0 vs 2.5 sits on the boundary
    tight = plan(tolerances={"score": Tolerance(absolute=0.25)})
    assert {c.name: c.mismatches for c in compare_rows(LEFT, RIGHT, tight).columns}["score"] == 1


def test_bounded_samples_only_when_requested() -> None:
    left = [{"id": i, "name": "x", "score": 0.0} for i in range(1, 6)]
    right = [{"id": i, "name": "y", "score": 0.0} for i in range(1, 6)] + [{"id": 9, "name": "z", "score": 0.0}]
    report = compare_rows(left, right, plan(), sample_limit=2)
    assert report.columns[0].mismatches == 5  # counts are complete
    assert len(report.samples["mismatch:name"]) == 2  # samples are bounded
    assert report.samples["mismatch:name"][0] == {"key": {"id": 1}, "left": "x", "right": "y"}
    assert report.samples["extra_in_right"] == [{"id": 9}] and report.samples["missing_in_right"] == []
    assert compare_rows(left, right, plan()).samples == {}
    for bad in (0, -1, 1001, True, 1.5):
        with pytest.raises(QualityError):
            compare_rows(left, right, plan(), sample_limit=bad)  # type: ignore[arg-type]


def test_plan_selection_exclusion_and_unsupported_types_are_diagnosed() -> None:
    left = {
        "id": "int",
        "a": "int",
        "m": "map<string,int>",
        "b": "binary",
        "arr": "array<int>",
        "s": "string",
        "x": "int",
    }
    right = {
        "id": "bigint",
        "a": "double",
        "m": "map<string,int>",
        "b": "binary",
        "arr": "array<int>",
        "s": "int",
        "y": "int",
    }
    auto = plan_comparison(left, right, ["id"], exclude=["arr"])
    assert [c.name for c in auto.columns] == ["a"]  # int vs double are both numeric; id int vs bigint too
    codes = {(d.code, d.column): d.severity for d in auto.diagnostics}
    assert codes == {
        ("unsupported_type", "m"): "warning",
        ("unsupported_type", "b"): "warning",
        ("type_mismatch", "s"): "warning",
        ("column_only_left", "x"): "warning",
        ("column_only_right", "y"): "warning",
    }
    assert auto.executable  # warnings do not block
    explicit = plan_comparison(left, right, ["id"], columns=["a", "m", "ghost"])
    assert not explicit.executable
    assert {(d.code, d.column) for d in explicit.diagnostics if d.severity == "error"} == {
        ("unsupported_type", "m"),
        ("column_missing", "ghost"),
    }
    blocked = compare_rows([], [], explicit)
    assert blocked.status == "invalid" and blocked.left is None and blocked.reasons


def test_plan_key_diagnostics() -> None:
    assert {d.code for d in plan_comparison(SCHEMA, SCHEMA, []).diagnostics} == {"no_keys"}
    assert {d.code for d in plan_comparison(SCHEMA, SCHEMA, ["nope"]).diagnostics} == {"key_missing"}
    assert {d.code for d in plan_comparison({"k": "map<string,int>"}, {"k": "map<string,int>"}, ["k"]).diagnostics} == {
        "key_unsupported_type"
    }
    assert {d.code for d in plan_comparison({"k": "int"}, {"k": "string"}, ["k"]).diagnostics} == {"key_type_mismatch"}
    assert "key_selected_as_value" in {d.code for d in plan(columns=["id"]).diagnostics}
    assert "tolerance_ignored" in {d.code for d in plan(tolerances={"name": Tolerance(absolute=1)}).diagnostics}
    assert "tolerance_unused" in {
        d.code for d in plan(columns=["name"], tolerances={"score": Tolerance(absolute=1)}).diagnostics
    }


def test_plan_and_report_round_trip_with_stable_json() -> None:
    chosen = plan(tolerances={"score": Tolerance(relative=0.25)}, left="before", right="after")
    assert ComparisonPlan.from_dict(chosen.to_dict()) == chosen
    assert chosen.to_json() == ComparisonPlan.from_dict(chosen.to_dict()).to_json()
    report = compare_rows(LEFT, RIGHT, chosen, sample_limit=3)
    rebuilt = ComparisonReport.from_dict(report.to_dict())
    assert rebuilt.to_json() == report.to_json()
    assert "different" in report.to_text() and "name" in report.to_text()
    with pytest.raises(QualityError):
        ComparisonPlan.from_dict({**chosen.to_dict(), "version": 99})


D = decimal.Decimal
NUM = {"a": "int", "b": "int", "amt": "decimal(30,4)", "x": "double", "s": "string"}


def num_plan() -> ComparisonPlan:
    return plan_comparison(NUM, NUM, ["a", "b"])


def row(a: int, b: int, **cells: object) -> dict[str, object]:
    base: dict[str, object] = {"a": a, "b": b, "amt": D(0), "x": 0.0, "s": "k"}
    return base | cells


def column(report: ComparisonReport, name: str):  # noqa: ANN201
    return next(c for c in report.columns if c.name == name)


def test_severity_is_off_by_default_and_output_is_unchanged() -> None:
    report = compare_rows([row(1, 1, x=1.0)], [row(1, 1, x=5.0)], num_plan(), sample_limit=2)
    assert not report.numeric_severity and column(report, "x").max_abs_deviation is None
    data = report.to_dict()
    assert "numeric_severity" not in data and all("max_abs_deviation" not in c for c in data["columns"])  # type: ignore[attr-defined]
    assert report.samples["mismatch:x"] == [{"key": {"a": 1, "b": 1}, "left": 1.0, "right": 5.0}]
    assert "deviation" not in report.to_text()


def test_max_deviation_and_samples_ordered_by_largest_deviation_with_composite_key_ties() -> None:
    left = [row(1, 1, x=0.0), row(1, 2, x=0.0), row(2, 1, x=0.0), row(2, 2, x=0.0), row(3, 1, x=1.0), row(3, 2, x=0.0)]
    right = [
        row(1, 1, x=-2.0),  # |dev| 2
        row(1, 2, x=0.5),  # 0.5
        row(2, 1, x=2.0),  # 2 ties with (1, 1)
        row(2, 2, x=0.0),  # match
        row(3, 1, x=1.0),  # match
        row(3, 2, x=float("nan")),  # mismatch, ineligible
    ]
    report = compare_rows(left, right, num_plan(), sample_limit=3, numeric_severity=True)
    assert column(report, "x").mismatches == 4 and column(report, "x").max_abs_deviation == "2"
    samples = report.samples["mismatch:x"]
    assert [s["key"] for s in samples] == [{"a": 1, "b": 1}, {"a": 2, "b": 1}, {"a": 1, "b": 2}]  # type: ignore[index]
    assert [s["abs_deviation"] for s in samples] == ["2", "2", "0.5"]  # type: ignore[index]
    all_of_them = compare_rows(left, right, num_plan(), sample_limit=10, numeric_severity=True).samples["mismatch:x"]
    assert all_of_them[-1]["key"] == {"a": 3, "b": 2} and all_of_them[-1]["abs_deviation"] is None  # type: ignore[index]
    assert len(all_of_them) == 4  # matching pairs are never sampled
    assert compare_rows(left, right, num_plan(), numeric_severity=True).samples == {}  # no limit, no samples


def test_decimal_deviation_is_exact_and_normalized() -> None:
    big = D("123456789012345678901234.5678")
    assert absolute_deviation(big, D("0.0001")) == D("123456789012345678901234.5677")
    left, right = [row(1, 1, amt=D("10.50"))], [row(1, 1, amt=D("10.5000001"))]
    report = compare_rows(left, right, num_plan(), numeric_severity=True)
    assert column(report, "amt").max_abs_deviation == "0.0000001"
    same = compare_rows([row(1, 1, amt=D("5.00"))], [row(1, 1, amt=D("0"))], num_plan(), numeric_severity=True)
    assert column(same, "amt").max_abs_deviation == "5"
    assert absolute_deviation(10**40, D("1")) == D(10**40 - 1)  # beyond the default 28 digits, still exact


def test_ineligible_pairs_keep_counts_but_give_no_metric() -> None:
    inf, nan = float("inf"), float("nan")
    for a, b in ((None, 1.0), (1.0, None), (nan, 1.0), (inf, 1.0), (1.0, -inf), (True, 1), ("1", 2), (D("NaN"), D(1))):
        assert absolute_deviation(a, b) is None
    assert absolute_deviation(1e308, -1e308) is None  # non-finite deviation
    assert absolute_deviation(-3, 4) == 7 and absolute_deviation(0, 0) == 0
    report = compare_rows([row(1, 1, x=1.0)], [row(1, 1, x=inf)], num_plan(), numeric_severity=True)
    assert column(report, "x").mismatches == 1 and column(report, "x").max_abs_deviation is None
    assert column(report, "s").max_abs_deviation is None  # non-numeric column


def test_empty_matching_and_within_tolerance_inputs() -> None:
    empty = compare_rows([], [], num_plan(), sample_limit=2, numeric_severity=True)
    assert all(c.max_abs_deviation is None for c in empty.columns)
    tolerant = plan_comparison(NUM, NUM, ["a", "b"], tolerances={"x": Tolerance(absolute=0.5)})
    report = compare_rows([row(1, 1, x=0.0)], [row(1, 1, x=0.5)], tolerant, sample_limit=2, numeric_severity=True)
    assert column(report, "x").mismatches == 0 and column(report, "x").max_abs_deviation is None
    assert "mismatch:x" not in report.samples


def test_severity_samples_stay_bounded_and_ranked_over_many_mismatches() -> None:
    left = [row(i, 0, x=0.0) for i in range(50)]
    right = [row(i, 0, x=float((i * 7) % 11)) for i in range(50)]
    report = compare_rows(left, right, num_plan(), sample_limit=3, numeric_severity=True)
    samples = report.samples["mismatch:x"]
    assert [s["abs_deviation"] for s in samples] == ["10", "10", "10"] and len(samples) == 3  # type: ignore[index]
    assert [s["key"]["a"] for s in samples] == sorted(s["key"]["a"] for s in samples)  # type: ignore[index]


def test_severity_report_round_trips_and_old_reports_load() -> None:
    report = compare_rows([row(1, 1, x=1.0)], [row(1, 1, x=4.0)], num_plan(), sample_limit=1, numeric_severity=True)
    again = ComparisonReport.from_dict(json.loads(report.to_json()))
    assert again == report and again.to_json() == report.to_json()
    assert json.loads(report.to_json())["numeric_severity"] is True
    plain = compare_rows([row(1, 1, x=1.0)], [row(1, 1, x=4.0)], num_plan(), sample_limit=1)
    assert ComparisonReport.from_dict(json.loads(plain.to_json())) == plain


def test_wide_decimal_pairs_compute_and_only_unrepresentable_rows_raise() -> None:
    wide = {"a": "int", "b": "int", "amt": "decimal(38,2)"}
    plan = plan_comparison(wide, wide, ["a", "b"])
    ok = compare_rows(
        [row(1, 1, amt=D("1.00"))], [row(1, 1, amt=D("2.50"))], plan, sample_limit=2, numeric_severity=True
    )
    assert column(ok, "amt").max_abs_deviation == "1.5"
    assert ok.samples["mismatch:amt"][0]["abs_deviation"] == "1.5"  # type: ignore[index]
    zero_scale = {"a": "int", "b": "int", "amt": "decimal(38,0)"}
    one = compare_rows(
        [row(1, 1, amt=D(1))],
        [row(1, 1, amt=D(2))],
        plan_comparison(zero_scale, zero_scale, ["a", "b"]),
        numeric_severity=True,
    )
    assert column(one, "amt").max_abs_deviation == "1"
    huge = D("9" * 36 + ".99")
    left = [row(1, 1, amt=D("1.00")), row(2, 1, amt=huge)]
    right = [row(1, 1, amt=D("2.00")), row(2, 1, amt=-huge)]
    with pytest.raises(QualityError, match="'amt'"):
        compare_rows(left, right, plan, numeric_severity=True)
    assert column(compare_rows(left, right, plan), "amt").mismatches == 2  # no severity, no raise


def test_deviation_digits_ignore_trailing_zeros() -> None:
    assert deviation_digits(D("1.50")) == 2 and deviation_digits(D(10**37)) == 38 and deviation_digits(D(10**38)) == 39
    assert deviation_digits(D("0.001")) == 3 and deviation_digits(D(0)) == 1
    assert deviation_digits(D("9" * 36 + ".99")) == 38


def test_spark_plan_time_type_arithmetic_no_longer_refuses_wide_decimals() -> None:
    from bricksmith.quality.spark import _narrow_target, _precision_scale  # noqa: PLC0415

    def column_of(left: str, right: str) -> object:
        return plan_comparison({"k": "int", "v": left}, {"k": "int", "v": right}, ["k"]).columns[0]

    assert _narrow_target(column_of("decimal(30,4)", "decimal(30,4)")) == "decimal(30,4)"  # type: ignore[arg-type]
    assert _narrow_target(column_of("decimal(38,2)", "decimal(38,2)")) is None  # type: ignore[arg-type]
    assert _narrow_target(column_of("decimal(38,2)", "bigint")) is None  # type: ignore[arg-type]
    assert _precision_scale("decimal(38, 2)") == (38, 2) and _precision_scale("array<int>") is None


def test_deviation_report_keeps_all_38_digits_and_orders_by_them() -> None:
    schema = {"k": "int", "v": "decimal(38,37)"}
    plan = plan_comparison(schema, schema, ["k"])
    left = [{"k": 1, "v": D("0.25")}, {"k": 2, "v": D("0.25" + "0" * 34 + "1")}]
    right = [{"k": 1, "v": D(0)}, {"k": 2, "v": D(0)}]
    report = compare_rows(left, right, plan, sample_limit=5, numeric_severity=True)
    assert column(report, "v").max_abs_deviation == "0.25" + "0" * 34 + "1"
    samples = report.samples["mismatch:v"]
    assert [s["key"] for s in samples] == [{"k": 2}, {"k": 1}]  # type: ignore[index]
    assert samples[0]["abs_deviation"] == "0.25" + "0" * 34 + "1"  # type: ignore[index]


BREAKDOWN_SCHEMA = {"k": "int", "code": "string", "qty": "bigint", "price": "decimal(10,2)", "ratio": "double"}
BREAKDOWN_LEFT = [
    {"k": 1, "code": "a", "qty": 1, "price": D("1.50"), "ratio": 0.5},
    {"k": 2, "code": "a", "qty": 1, "price": D("1.50"), "ratio": float("nan")},
    {"k": 3, "code": "a", "qty": 1, "price": D("2.00"), "ratio": -0.0},
    {"k": 4, "code": "b", "qty": 5, "price": None, "ratio": 1.0},
    {"k": 5, "code": None, "qty": 7, "price": D("9.99"), "ratio": 1.0},
    {"k": 6, "code": "a", "qty": 1, "price": D("1.50"), "ratio": float("nan")},
]
BREAKDOWN_RIGHT = [
    {"k": 1, "code": "A", "qty": 3, "price": D("1.25"), "ratio": 0.75},
    {"k": 2, "code": "A", "qty": 3, "price": D("1.25"), "ratio": 0.75},
    {"k": 3, "code": "A", "qty": 0, "price": D("2.00"), "ratio": 0.0},  # -0.0 equals 0.0: no ratio mismatch
    {"k": 4, "code": "b", "qty": 5, "price": D("3.00"), "ratio": float("inf")},
    {"k": 5, "code": "z", "qty": 7, "price": D("9.99"), "ratio": 1.0},
    {"k": 6, "code": "A", "qty": 3, "price": D("1.25"), "ratio": 0.75},
]


def breakdown_report(limit: int = 10) -> ComparisonReport:
    plan = plan_comparison(BREAKDOWN_SCHEMA, BREAKDOWN_SCHEMA, ["k"])
    return compare_rows(BREAKDOWN_LEFT, BREAKDOWN_RIGHT, plan, breakdown_limit=limit)


def groups(report: ComparisonReport, name: str, limit: int | None = None) -> list[tuple[object, ...]]:
    return [
        (g.left, g.right, g.delta, g.count, [k["k"] for k in g.sample_keys])
        for g in report.column_breakdown(name, limit)
    ]


def test_breakdown_groups_mismatches_by_value_pair_most_frequent_first() -> None:
    report = breakdown_report()
    # three a->A rows, but only the first three keys are sampled; ties order by left then right, nulls first
    assert groups(report, "code") == [("a", "A", None, 4, [1, 2, 3]), (None, "z", None, 1, [5])]
    assert groups(report, "qty") == [(1, 3, "2", 3, [1, 2, 6]), (1, 0, "-1", 1, [3])]
    assert groups(report, "price") == [(D("1.50"), D("1.25"), "-0.25", 3, [1, 2, 6]), (None, D("3.00"), None, 1, [4])]


def test_breakdown_folds_nan_into_one_group_and_nulls_non_finite_deltas() -> None:
    ratio = breakdown_report().column_breakdown("ratio")
    assert [(g.count, g.right, g.delta) for g in ratio] == [(2, 0.75, None), (1, 0.75, "0.25"), (1, float("inf"), None)]
    assert all(math.isnan(g.left) for g in ratio[:1])  # type: ignore[arg-type]
    assert [g.left for g in ratio[1:]] == [0.5, 1.0]  # ties order by left ascending


def test_breakdown_limit_bounds_groups_and_the_read() -> None:
    report = breakdown_report(limit=1)
    assert groups(report, "code") == [("a", "A", None, 4, [1, 2, 3])]
    assert groups(breakdown_report(), "code", 1) == groups(report, "code")
    assert len(breakdown_report().column_breakdown("code", 10)) == 2  # any limit up to the kept one reads
    with pytest.raises(QualityError, match="exceeds"):
        report.column_breakdown("code", 2)
    for name in ("missing", "k"):  # a key is not a compared column
        with pytest.raises(QualityError, match="not compared"):
            report.column_breakdown(name)
    with pytest.raises(QualityError, match="no breakdown"):
        compare_rows(LEFT, RIGHT, plan()).column_breakdown("name")
    for bad in (0, 1001, True, "3"):
        with pytest.raises(QualityError, match="breakdown_limit"):
            compare_rows(LEFT, RIGHT, plan(), breakdown_limit=bad)  # type: ignore[arg-type]


def test_breakdown_columns_without_mismatches_and_identical_data_are_empty() -> None:
    same = compare_rows(LEFT, LEFT, plan(), breakdown_limit=3)
    assert same.column_breakdown("name") == () and same.breakdowns == {}


def test_breakdown_serializes_only_when_requested_and_round_trips() -> None:
    plain = compare_rows(LEFT, RIGHT, plan())
    assert "breakdowns" not in plain.to_dict() and "breakdown_limit" not in plain.to_dict()
    report = breakdown_report(limit=2)
    data = json.loads(report.to_json())
    assert data["breakdown_limit"] == 2
    assert data["breakdowns"]["price"][0] == {
        "count": 3,
        "delta": "-0.25",
        "left": "1.50",
        "right": "1.25",
        "sample_keys": [{"k": 1}, {"k": 2}, {"k": 6}],
    }
    again = ComparisonReport.from_dict(data)
    assert again.to_dict() == data
    assert [g.count for g in again.column_breakdown("qty")] == [3, 1]
    assert "'a' -> 'A': 4" in report.to_text() and "1 -> 3: 3 (delta 2)" in report.to_text()


def test_signed_delta_is_right_minus_left() -> None:
    assert signed_delta(2, 5) == "3" and signed_delta(5, 2) == "-3"
    assert signed_delta(D("1.10"), D("1.35")) == "0.25" and signed_delta(0.5, 0.75) == "0.25"
    assert signed_delta(1, None) is None and signed_delta("a", "b") is None and signed_delta(True, 2) is None  # noqa: FBT003 - bool is a refused operand
    assert signed_delta(float("nan"), 1.0) is None and signed_delta(-1e308, 1e308) is None
