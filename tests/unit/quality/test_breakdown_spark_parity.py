"""The grouped mismatch breakdown is identical on a local Spark session and in the pure-Python engine.

Skipped where pyspark is missing or cannot start a local session (Databricks Connect refuses one); the local-Spark
gate (``scripts/local_spark_check.py``) runs it with the skip turned into a failure. Frames are built in memory.
"""

from __future__ import annotations

import decimal
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.quality import compare, compare_rows, plan_for_frames

if TYPE_CHECKING:
    from collections.abc import Sequence

D = decimal.Decimal
DDL = "a INT, b INT, label STRING, qty BIGINT, amt DECIMAL(12,3), ratio DOUBLE"
NAMES = ["a", "b", "label", "qty", "amt", "ratio"]
NAN, INF = float("nan"), float("inf")

LEFT = [
    (1, 1, "x", 1, D("1.500"), 0.5),
    (1, 2, "x", 1, D("1.500"), NAN),
    (2, 1, "x", 1, D("2.000"), -0.0),
    (2, 2, "y", 5, None, 1.0),
    (3, 1, None, 7, D("9.990"), 1.0),
    (3, 2, "x", 1, D("1.500"), NAN),
    (4, 1, "y", 2, D("4.000"), 2.0),
    (4, 2, "w", 2, D("4.000"), 2.0),
    (5, 1, "same", 9, D("0.000"), 3.0),
]
RIGHT = [
    (1, 1, "X", 3, D("1.250"), 0.75),
    (1, 2, "X", 3, D("1.250"), 0.75),
    (2, 1, "X", 0, D("2.000"), 0.0),
    (2, 2, "y", 5, D("3.000"), INF),
    (3, 1, "z", 7, D("9.990"), 1.0),
    (3, 2, "X", 3, D("1.250"), 0.75),
    (4, 1, "Y", 4, D("3.000"), 1.0),
    (4, 2, "W", 4, D("3.000"), 1.0),
    (5, 1, "same", 9, D("0.000"), 3.0),
]


def _rows(rows: Sequence[tuple[object, ...]]) -> list[dict[str, object]]:
    return [dict(zip(NAMES, r, strict=True)) for r in rows]


@pytest.mark.parametrize("limit", [1, 2, 10])
def test_spark_breakdown_matches_the_row_engine(local_spark: Any, limit: int) -> None:  # noqa: ANN401
    lf, rf = local_spark.createDataFrame(LEFT, DDL), local_spark.createDataFrame(RIGHT, DDL)
    plan = plan_for_frames(lf, rf, ["a", "b"])
    spark = compare(lf, rf, plan, sample_limit=2, breakdown_limit=limit)
    local = compare_rows(_rows(LEFT), _rows(RIGHT), plan, sample_limit=2, breakdown_limit=limit)
    assert spark.to_dict() == local.to_dict()
    for column in plan.columns:
        assert [g.to_dict() for g in spark.column_breakdown(column.name)] == [
            g.to_dict() for g in local.column_breakdown(column.name)
        ]
    label = spark.column_breakdown("label")
    assert (label[0].left, label[0].right, label[0].count) == ("x", "X", 4)
    assert [k["b"] for k in label[0].sample_keys] == [1, 2, 1]  # the three smallest keys, in key order
    assert [(g.delta, g.count) for g in spark.column_breakdown("qty")[:2]] == [("2", 3), ("2", 2)][
        :limit
    ]  # 1->3 three times, 2->4 twice


def test_spark_without_breakdown_serializes_as_before(local_spark: Any) -> None:  # noqa: ANN401
    lf, rf = local_spark.createDataFrame(LEFT, DDL), local_spark.createDataFrame(RIGHT, DDL)
    plan = plan_for_frames(lf, rf, ["a", "b"])
    data = compare(lf, rf, plan).to_dict()
    assert "breakdowns" not in data
    assert data == compare_rows(_rows(LEFT), _rows(RIGHT), plan).to_dict()
