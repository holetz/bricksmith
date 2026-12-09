"""One task at two Git revisions on identical frozen Spark inputs, compared on its declared key.

Runs on a classic local Spark session: ``uv run --isolated --with pyspark==4.0.1 pytest tests/jvm -q``.
"""
# ruff: noqa: ANN401 - Spark frames are untyped here

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import textwrap
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.context import ExecutionContext
from bricksmith.errors import EXIT_OK, EXIT_VALIDATION
from bricksmith.quality.counterfactual import MATERIALIZED, run_counterfactual
from bricksmith.runner import InMemoryTableIO

if TYPE_CHECKING:
    from collections.abc import Iterator

CTX = ExecutionContext(environment="test", parameters={})
DAY = date(2026, 11, 3)
TASK = "main.sales.totals"
ORDERS = "main.sales.orders"
TOTALS = "main.sales.totals"

PROJECT = """
    from pyspark.sql import functions as F

    from bricksmith.tasks import SliceTable, Task


    class Source(Task):
        outputs = "orders"

        def run(self, ctx):
            ctx.write("orders", [])


    class Totals(SliceTable):
        schema = {{"id": "bigint", "day": "date", "amount": "double"}}
        primary_key = ("id", "day")
        period = "day"
        period_column = "day"
        reads = ("orders",)

        def build(self, ctx):
            orders = ctx.read("orders")
            return orders.select(
                "id", F.lit(ctx.period.end).alias("day"), ({expression}).cast("double").alias("amount")
            )
"""


@pytest.fixture(scope="module")
def counterfactual_spark() -> Iterator[Any]:
    pyspark = pytest.importorskip("pyspark")
    if not (Path(pyspark.__file__).parent / "jars").is_dir():
        pytest.skip("classic pyspark is not installed (run with uv run --isolated --with pyspark==4.0.1)")
    if shutil.which("java") is None:
        pytest.skip("java is not on PATH")
    os.environ["PYSPARK_PYTHON"] = sys.executable
    from pyspark.sql import SparkSession  # noqa: PLC0415  # pyright: ignore[reportMissingImports]

    session = (
        SparkSession.builder.master("local[2]")
        .appName("bricksmith-counterfactual")
        .config("spark.ui.enabled", "false")
        .config("spark.sql.shuffle.partitions", "4")
        .getOrCreate()
    )
    session.sparkContext.setLogLevel("ERROR")
    yield session
    session.stop()


def git(root: Path, *argv: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *argv],
        cwd=root,
        capture_output=True,
        check=True,
    )


def commit(root: Path, expression: str) -> None:
    path = root / "catalogs/main/sales/tables.py"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(PROJECT.format(expression=expression)), encoding="utf-8")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", expression)


@pytest.fixture
def counterfactual_repo(tmp_path: Path) -> Path:
    git(tmp_path, "init", "-q")
    commit(tmp_path, 'F.col("amount")')
    commit(tmp_path, 'F.when(F.col("id") % 2 == 0, F.col("amount") * 2).otherwise(F.col("amount"))')
    commit(tmp_path, 'F.col("amount") + 0')
    return tmp_path


class LiveIO(InMemoryTableIO):
    """Replaces the live input after every read, so only a frozen read stays identical across the runs."""

    def __init__(self, counterfactual_spark: Any, rows: int) -> None:
        super().__init__({ORDERS: orders(counterfactual_spark, rows)})
        self.spark = counterfactual_spark
        self.size = rows

    def read(self, physical: str) -> object:
        frame = super().read(physical)
        self.size += 7
        self.tables[physical] = orders(self.spark, self.size)
        return frame


def orders(counterfactual_spark: Any, rows: int) -> Any:
    return counterfactual_spark.range(1, rows + 1).selectExpr("id", "cast(id * 1.5 as double) as amount")


def test_a_change_is_keyed_on_the_declared_key_over_frozen_frames(
    counterfactual_repo: Path, counterfactual_spark: Any
) -> None:
    io = LiveIO(counterfactual_spark, 40)
    result = run_counterfactual(
        counterfactual_repo,
        task=TASK,
        rev_a="HEAD~2",
        rev_b="HEAD~1",
        period=DAY,
        context=CTX,
        table_io=io,
        sample_limit=3,
    )
    assert io.reads == [ORDERS]
    assert [i.mode for i in result.inputs] == [MATERIALIZED]
    comparison = result.report.comparisons[TOTALS]
    assert comparison.plan.keys == ("id", "day")
    assert comparison.matched_keys == 40
    assert comparison.missing_in_right == comparison.extra_in_right == 0
    assert comparison.rows_with_differences == 20
    assert result.exit_code == EXIT_VALIDATION
    assert io.writes == []


def test_an_equivalent_rewrite_passes(counterfactual_repo: Path, counterfactual_spark: Any) -> None:
    io = LiveIO(counterfactual_spark, 25)
    result = run_counterfactual(
        counterfactual_repo, task=TASK, rev_a="HEAD~2", rev_b="HEAD", period=DAY, context=CTX, table_io=io
    )
    assert result.report.verdict == "pass"
    assert result.report.comparisons[TOTALS].matched_keys == 25
    assert result.exit_code == EXIT_OK
