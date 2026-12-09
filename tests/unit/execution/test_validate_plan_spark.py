"""run validate-plan on a local Spark session: a lazy plan's schema is read with no job and nothing is written.

Skipped where pyspark is missing or cannot start a local session (Databricks Connect refuses one); the local-Spark
gate (``scripts/local_spark_check.py``) runs it with the skip turned into a failure. Tables live in a temporary
location of the in-memory catalog and are dropped at the end.
"""

from __future__ import annotations

import textwrap
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.context import ExecutionContext
from bricksmith.graph import load_graph
from bricksmith.plan import build_plan
from bricksmith.runner.validate import MISMATCH, OK, SparkSchemaReader, validate_plan_schemas

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping
    from pathlib import Path

CTX = ExecutionContext(environment="test", parameters={})
SOURCE = "spark_catalog.default.vp_source"
LIVE = "spark_catalog.default.totals"
PROJECT = f"""
    from bricksmith.tasks import OverwriteTable


    def _totals(ctx, id_type):
        from pyspark.sql import functions as F

        source = ctx.read_external("{SOURCE}")
        return source.groupBy(F.col("id").cast(id_type).alias("id")).agg(
            F.sum("amount").cast("decimal(10,2)").alias("amount")
        )


    class Totals(OverwriteTable):
        schema = {{"id": "bigint", "amount": "decimal(10,2)"}}
        external = "{SOURCE}"

        def build(self, ctx):
            return _totals(ctx, "bigint")


    class NarrowTotals(OverwriteTable):
        schema = {{"id": "bigint", "amount": "decimal(10,2)"}}
        external = "{SOURCE}"

        def build(self, ctx):
            return _totals(ctx, "int")


    class CountedTotals(OverwriteTable):
        schema = {{"id": "bigint", "amount": "decimal(10,2)"}}
        external = "{SOURCE}"

        def build(self, ctx):
            frame = _totals(ctx, "bigint")
            frame.count()
            return frame
"""


class SparkReads:
    """Reads tables through the session and records any write, which validation must never make."""

    def __init__(self, spark: Any) -> None:  # noqa: ANN401 - Spark session
        self.spark = spark
        self.writes: list[str] = []

    def read(self, physical: str) -> object:
        return self.spark.table(physical)

    def write(
        self, physical: str, data: object, *, operation: str, options: Mapping[str, object] | None = None
    ) -> None:
        del data, operation, options
        self.writes.append(physical)


@pytest.fixture
def tables(local_spark: Any, tmp_path: Path) -> Iterator[Any]:  # noqa: ANN401 - Spark session
    rows = {SOURCE: [(1, "2.50"), (1, "1.25"), (2, "4.00")], LIVE: [(1, "3.75"), (2, "4.00")]}
    for physical, folder in ((SOURCE, "source"), (LIVE, "live")):
        location = (tmp_path / folder).as_uri()
        local_spark.sql(
            f"CREATE TABLE {physical} (id BIGINT, amount DECIMAL(10,2)) USING parquet LOCATION '{location}'"
        )
        frame = local_spark.createDataFrame(rows[physical], "id bigint, amount string")
        frame.selectExpr("id", "CAST(amount AS DECIMAL(10,2)) AS amount").write.insertInto(physical)
    yield local_spark
    for physical in (SOURCE, LIVE):
        local_spark.sql(f"DROP TABLE IF EXISTS {physical}")


@pytest.fixture
def validate_plan_spark_root(tmp_path: Path) -> Path:
    path = tmp_path / "project/catalogs/spark_catalog/default/tables.py"
    path.parent.mkdir(parents=True)
    path.write_text(textwrap.dedent(PROJECT), encoding="utf-8")
    return tmp_path / "project"


def jobs(spark: Any) -> set[int]:  # noqa: ANN401 - Spark session
    return set(spark.sparkContext.statusTracker().getJobIdsForGroup(None))


def validate(spark: Any, validate_plan_spark_root: Path, *tasks: str) -> tuple[dict[str, Any], set[int], SparkReads]:  # noqa: ANN401
    graph = load_graph(validate_plan_spark_root, context=CTX)
    plan = build_plan(graph, roots=[f"spark_catalog.default.{task}" for task in tasks])
    io = SparkReads(spark)
    before = jobs(spark)
    found = validate_plan_schemas(
        plan, validate_plan_spark_root, CTX, io, reader=SparkSchemaReader(lambda: spark), timeout=120
    )
    started = jobs(spark) - before
    return {check.task_id.rsplit(".", 1)[-1]: check for check in found}, started, io


def test_a_lazy_plan_is_validated_with_no_spark_job_and_nothing_written(
    tables: Any,  # noqa: ANN401
    validate_plan_spark_root: Path,
) -> None:
    rows = tables.table(LIVE).collect()
    found, started, io = validate(tables, validate_plan_spark_root, "totals", "narrow_totals")
    assert started == set()
    assert io.writes == []
    assert sorted(tables.table(LIVE).collect()) == sorted(rows)
    totals, narrow = found["totals"], found["narrow_totals"]
    assert (totals.state, totals.live_exists, totals.declared, totals.live) == (OK, True, (), ())
    assert totals.columns == {"id": "bigint", "amount": "decimal(10,2)"}
    assert narrow.state == MISMATCH
    assert narrow.declared == ("wrong type: id (declared bigint, built int)",)
    assert (narrow.live, narrow.live_exists) == ((), False)


def test_a_build_that_runs_an_action_starts_jobs_the_lazy_ones_do_not(
    tables: Any,  # noqa: ANN401
    validate_plan_spark_root: Path,
) -> None:
    _, started, _ = validate(tables, validate_plan_spark_root, "counted_totals")
    assert started
