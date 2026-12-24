"""When an alert was first seen, over the real merge: the table writer's own ``MERGE`` on a local Delta table."""
# ruff: noqa: ANN401, S608 - Spark objects are untyped here, and the statements name the tables of the test

from __future__ import annotations

import importlib.util
import os
import shutil
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.monitor.errors import MonitorError
from bricksmith.monitor.model import tables as model_tables
from bricksmith.monitor.model.ops import ModelOperations
from bricksmith.monitor.stability.config import parse_config
from bricksmith.monitor.stability.engine import CheckResult, MemoryStore, check
from bricksmith.monitor.stability.hook import _IOStore, _write_tables
from bricksmith.monitor.stability.ops import Operations
from bricksmith.monitor.stability.tables import (
    ALERTS,
    KINDS,
    RUNS,
    merge_rows,
    table_name,
    view_statements,
    write_options,
)
from bricksmith.storage.spark import SparkTableIO

if TYPE_CHECKING:
    from collections.abc import Iterator

SCOPE = "mon"
CONFIG = {
    "period": "month",
    "psi_limits": "fixed",
    "min_rows_per_bin": 0,
    "persistence": {"immediate_red": True},
}


def checked(
    store: Any,
    day: str,
    *,
    drift: bool = True,
    dataset: str = "orders",
    months: tuple[int, ...] = (0, 1, 2, 3),
    **more: Any,
) -> CheckResult:
    """Check ``months`` of ``dataset`` as the run of ``day`` would; with ``drift`` the ones after the second moved."""
    rows = [
        {"month": f"2026-{m + 1:02d}", "amount": float(i % 20 + (40 if drift and m > 1 else 0))}
        for m in months
        for i in range(60)
    ]
    now = f"{day}T06:00:00+00:00"
    return check(rows, parse_config({**CONFIG, **more}), store, dataset=dataset, run_id=f"run-{day}", now=now)


def in_memory(store: MemoryStore, day: str, **options: Any) -> dict[str, dict[str, Any]]:
    """Run a check over ``store``, keep its rows and return the stored alerts by id."""
    for kind, rows in checked(store, day, **options).tables.items():
        store.tables[kind] = merge_rows(kind, store.tables.get(kind, []), rows)
    return {r["alert_id"]: r for r in store.tables[ALERTS]}


def test_an_alert_keeps_its_first_date_and_a_new_one_takes_the_date_of_the_run() -> None:
    store = MemoryStore()
    first = in_memory(store, "2026-05-01")
    assert first
    assert {r["first_seen_at"][:10] for r in first.values()} == {"2026-05-01"}
    again = in_memory(store, "2026-05-09")
    assert {r["updated_at"][:10] for r in again.values()} == {"2026-05-09"}
    assert {r["first_seen_at"][:10] for r in again.values()} == {"2026-05-01"}
    both = in_memory(store, "2026-05-10", dataset="stock")
    assert {(r["dataset"], r["first_seen_at"][:10]) for r in both.values()} == {
        ("orders", "2026-05-01"),
        ("stock", "2026-05-10"),
    }


def test_an_alert_stored_before_the_column_has_no_first_date() -> None:
    store = MemoryStore()
    in_memory(store, "2026-05-01")
    for row in store.tables[ALERTS]:
        del row["first_seen_at"]
    assert {r["first_seen_at"] for r in in_memory(store, "2026-05-09").values()} == {None}


def test_an_alert_that_was_superseded_and_comes_back_keeps_its_first_date() -> None:
    store = MemoryStore()
    in_memory(store, "2026-05-01")
    for row in store.tables[ALERTS]:
        row["state"] = "superseded"
    back = in_memory(store, "2026-05-09")
    assert "open" in {r["state"] for r in back.values()}
    assert {r["first_seen_at"][:10] for r in back.values()} == {"2026-05-01"}


@pytest.fixture(scope="module")
def delta(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Any]:
    """A one-core local session with Delta; skipped where pyspark's jars, delta-spark or Java are missing."""
    spec = importlib.util.find_spec("pyspark")
    ready = spec is not None and spec.origin is not None and (Path(spec.origin).parent / "jars").is_dir()
    if not ready or importlib.util.find_spec("delta") is None or shutil.which("java") is None:
        reason = "needs classic pyspark, delta-spark and Java (scripts/local_spark_check.py)"
        if os.environ.get("BRICKSMITH_REQUIRE_LOCAL_SPARK") == "true":
            pytest.fail(reason)
        pytest.skip(reason)
    from delta import configure_spark_with_delta_pip  # noqa: PLC0415  # pyright: ignore[reportMissingImports]
    from pyspark.sql import SparkSession  # noqa: PLC0415  # pyright: ignore[reportMissingImports]

    builder = (
        SparkSession.builder.master("local[1]")
        .config("spark.ui.enabled", "false")
        .config("spark.sql.shuffle.partitions", "1")
        .config("spark.sql.sources.default", "delta")
        .config("spark.databricks.delta.snapshotPartitions", "1")
        .config("spark.sql.warehouse.dir", str(tmp_path_factory.mktemp("warehouse")))
        .config("spark.sql.extensions", "io.delta.sql.DeltaSparkSessionExtension")
        .config("spark.sql.catalog.spark_catalog", "org.apache.spark.sql.delta.catalog.DeltaCatalog")
    )
    session = configure_spark_with_delta_pip(builder).getOrCreate()
    session.sparkContext.setLogLevel("ERROR")
    yield session
    session.stop()


class Warehouse:
    """Run the statements of the operations on local Spark; numbers come back as text, as the warehouse sends them."""

    def __init__(self, spark: Any) -> None:
        self.spark, self.statements = spark, 0

    def run(self, statement: str, params: Any = None) -> list[dict[str, Any]]:
        self.statements += 1
        try:
            found = self.spark.sql(statement, args=dict(params or {})).collect()
        except Exception as error:  # noqa: BLE001 - every failure of the engine is one of the runner
            raise MonitorError(str(error)) from None
        return [{k: None if v is None else str(v) for k, v in r.asDict().items()} for r in found]


class Monitor:
    """One dataset checked run after run, its rows stored by the real table writer."""

    def __init__(self, spark: Any) -> None:
        spark.sql(f"DROP SCHEMA IF EXISTS {SCOPE} CASCADE")
        spark.sql(f"CREATE SCHEMA {SCOPE}")
        self.spark, self.io = spark, SparkTableIO(spark)
        self.tables = {kind: table_name(SCOPE, "stability_", kind) for kind in KINDS}
        kinds = {physical: kind for kind, physical in self.tables.items()}

        def write(physical: str, data: object, *, operation: str) -> None:
            self.io.write(physical, data, operation=operation, options=write_options(kinds[physical]))

        self.ctx: Any = SimpleNamespace(io=self.io, write=write)
        self.store = _IOStore(self.ctx, self.tables, spark)

    def run(self, day: str, **options: Any) -> CheckResult:
        found = checked(self.store, day, **options)
        _write_tables(self.ctx, self.store, found.tables)
        return found

    def as_before_the_column(self, kind: str = ALERTS, column: str = "first_seen_at") -> None:
        """Put a table in the shape an earlier release wrote: the same rows without ``column``."""
        table = self.tables[kind]
        self.spark.sql(f"CREATE TABLE {SCOPE}.old AS SELECT * EXCEPT ({column}) FROM {table}")
        self.spark.sql(f"DROP TABLE {table}")
        self.spark.sql(f"ALTER TABLE {SCOPE}.old RENAME TO {table}")

    def ops(self, day: str) -> Operations:
        """Return the operations as they are on ``day``, their statements run by this session."""
        return Operations(Warehouse(self.spark), SCOPE, now=lambda: f"{day}T09:00:00+00:00")

    def query(self, sql: str) -> list[dict[str, Any]]:
        return [r.asDict() for r in self.spark.sql(sql).collect()]

    def response(self) -> dict[str, dict[str, Any]]:
        """Return the ``alert_response`` view, by alert."""
        for statement in view_statements(SCOPE):
            self.spark.sql(statement)
        return {r["alert_id"]: r for r in self.query(f"SELECT * FROM {SCOPE}.stability_alert_response")}


def test_the_first_date_of_an_alert_does_not_move_when_it_is_seen_again(delta: Any) -> None:
    monitor = Monitor(delta)
    monitor.run("2026-05-01")
    first = monitor.response()
    assert first
    assert {r["first_seen"][:10] for r in first.values()} == {"2026-05-01"}
    monitor.run("2026-05-09")
    again = monitor.response()
    assert set(again) == set(first)
    assert any("MERGE INTO" in s.sql for p in monitor.io.plans for s in p.steps)
    assert {r["first_seen"][:10] for r in again.values()} == {"2026-05-01"}


@pytest.mark.parametrize("drift", [True, False])
def test_an_alerts_table_of_an_earlier_release_gets_the_column_and_keeps_its_rows(delta: Any, *, drift: bool) -> None:
    monitor = Monitor(delta)
    monitor.run("2026-05-01")
    monitor.as_before_the_column()
    before = {r["alert_id"] for r in monitor.query(f"SELECT alert_id FROM {monitor.tables[ALERTS]}")}
    monitor.run("2026-05-09", dataset="orders" if drift else "stock", drift=drift)  # without drift no alert is written
    after = monitor.response()
    assert set(after) == before
    assert {r["first_seen"] for r in after.values()} == {None}


def test_the_response_time_counts_from_the_first_date_over_the_tables_the_writer_wrote(delta: Any) -> None:
    monitor = Monitor(delta)
    for name in ("orders", "stock"):
        monitor.run("2026-05-01", dataset=name)
        monitor.run("2026-05-09", dataset=name)
    found = monitor.query(f"SELECT dataset, alert_id FROM {monitor.tables[ALERTS]} ORDER BY alert_id")
    assert len(found) >= 6
    empty = monitor.ops("2026-05-10").response()
    assert (empty.alerts, empty.days, empty.undated) == (0, None, 0)

    def decide(day: str, row: dict[str, Any]) -> None:
        monitor.ops(day).act(
            dataset=row["dataset"], alert_id=row["alert_id"], action="analysis", reason="r", author="a"
        )

    for row in found[:4]:
        decide("2026-05-04", row)
    few = monitor.ops("2026-05-10").response()
    assert (few.alerts, few.days) == (4, None)
    decide("2026-05-11", found[4])  # the sixth alert has no action, and is not behind the median
    decide("2026-05-30", found[0])  # a later decision does not move the first one
    latest = {r["alert_id"]: r["created_at"][:10] for r in monitor.ops("2026-05-31").latest_decisions()}
    assert latest == dict(
        zip((r["alert_id"] for r in found), ("2026-05-30", *["2026-05-04"] * 3, "2026-05-11"), strict=False)
    )
    assert {r["dataset"] for r in monitor.ops("2026-05-31").latest_decisions("orders")} == {"orders"}
    monitor.response()  # creates the views
    assert all(r["metric"] and r["last_period"] for r in monitor.ops("2026-05-31").alerts("orders"))
    whole = monitor.ops("2026-05-31").response()
    assert (whole.alerts, whole.days, whole.undated, whole.started) == (5, 3, 0, True)
    assert monitor.ops("2026-08-05").response().alerts == 1  # the others were decided more than 90 days before


def test_an_alert_from_an_earlier_release_stays_out_of_the_median(delta: Any) -> None:
    monitor = Monitor(delta)
    monitor.run("2026-05-01")
    monitor.as_before_the_column()
    row = monitor.query(f"SELECT dataset, alert_id FROM {monitor.tables[ALERTS]}")[0]
    ops = monitor.ops("2026-05-04")
    assert ops.response().started is False  # the message is the engine's own
    ops.act(dataset=row["dataset"], alert_id=row["alert_id"], action="analysis", reason="r", author="a")
    monitor.run("2026-05-09")
    found = ops.response()
    assert (found.alerts, found.days, found.undated, found.started) == (0, None, 1, True)


def test_the_periods_behind_are_those_of_the_last_run_of_each_dataset(delta: Any) -> None:
    monitor = Monitor(delta)
    monitor.run("2026-07-10", dataset="orders", months=(0, 1, 3), cadence="month")  # March, May and June are missing
    monitor.run("2026-07-10", dataset="stock", months=(0, 1), cadence="month")
    monitor.run("2026-07-11", dataset="stock", months=(0, 1, 2, 3, 4, 5), cadence="month")  # the data arrived
    monitor.run("2026-07-10", dataset="returns")
    found = monitor.ops("2026-07-12").behind()
    assert found.late == ({"name": "orders", "periods": 3},)
    assert (found.periods, found.declared, found.undeclared, found.unknown, found.started) == (3, 2, 1, 0, True)
    monitor.as_before_the_column(RUNS, "cadence")
    assert monitor.ops("2026-07-12").behind().started is False
    assert monitor.ops("2026-07-12").runs()  # the runs are read without the new column
    monitor.run("2026-07-12", dataset="returns")
    after = monitor.ops("2026-07-12").behind()
    assert (after.periods, after.declared, after.undeclared, after.unknown) == (3, 1, 1, 1)


def test_the_response_time_of_the_models_counts_from_the_first_finished_run(delta: Any) -> None:
    monitor = Monitor(delta)
    spark, prefix = monitor.spark, f"{SCOPE}.model_monitoring_"
    alerts = [f"credit|1|{metric}|2026-04" for metric in ("ks", "auc", "psi", "gini", "brier")]
    runs = {"r0": ("failed", "2026-05-01"), "r1": ("success", "2026-05-02"), "r2": ("partial", "2026-05-20")}
    stored = {
        model_tables.RUNS: [
            {"run_id": run, "model": "credit", "status": status, "finished_at": f"{day}T06:00:00+00:00"}
            for run, (status, day) in runs.items()
        ],
        model_tables.ALERTS: [
            {"model": "credit", "run_id": run, "alert_id": ident, "created_at": f"{day}T06:00:00+00:00"}
            for run, (_, day) in runs.items()
            for ident in alerts
        ],
        model_tables.ACTIONS: [],
    }
    for kind, rows in stored.items():
        monitor.io.write(
            prefix + kind, model_tables.to_frame(spark, kind, rows), operation="merge",
            options=model_tables.write_options(kind),
        )  # fmt: skip
    for ident in alerts:
        ops = ModelOperations(Warehouse(spark), SCOPE, now=lambda: "2026-05-21T09:00:00+00:00")
        ops.act(model="credit", alert_id=ident, action="analysis", reason="r", author="a")
    found = ModelOperations(Warehouse(spark), SCOPE, now=lambda: "2026-05-22T09:00:00+00:00").response()
    assert (found.alerts, found.days, found.undated) == (5, 19, 0)
