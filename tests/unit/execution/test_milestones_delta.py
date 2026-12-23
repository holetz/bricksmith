"""The milestone ledger in Delta: an append-only table, refused when an existing one is not, entries round-trip.

The fake runner checks the statements. The local Delta proof creates the table on a local Spark session and shows that
Delta itself rejects ``UPDATE`` and ``DELETE``; it is skipped where pyspark with its jars, delta-spark or Java is
missing: ``uv run --isolated --with pyspark==4.0.1 --with delta-spark==4.0.0 pytest
tests/unit/execution/test_milestones_delta.py -q -rs``.
"""

from __future__ import annotations

import importlib.util
import os
import shutil
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.errors import ConfigError
from bricksmith.monitor.errors import MonitorError
from bricksmith.monitor.stability.sql import SqlRunner
from bricksmith.runner.milestones import MilestoneGate, declare, standing, undo
from bricksmith.runner.milestones_delta import APPEND_ONLY, COLUMNS, DeltaMilestoneLedger

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping, Sequence

TABLE = "main.ops.milestones"


class FakeSql:
    """Records statements; keeps inserted rows; answers SHOW TBLPROPERTIES with ``append_only``."""

    def __init__(self, append_only: str = "true", *, exists: bool = True) -> None:
        self.append_only, self.exists = append_only, exists
        self.statements: list[str] = []
        self.rows: list[dict[str, object]] = []

    def run(self, statement: str, params: Mapping[str, object] | None = None) -> Sequence[Mapping[str, Any]]:
        self.statements.append(statement)
        if statement.startswith("SHOW TBLPROPERTIES"):
            return [{"key": APPEND_ONLY, "value": self.append_only}]
        if statement.startswith("INSERT"):
            self.rows.append(dict(params or {}))
        if statement.startswith("SELECT"):
            if not self.exists:
                msg = f"[TABLE_OR_VIEW_NOT_FOUND] The table or view {TABLE} cannot be found."
                raise RuntimeError(msg)
            period = (params or {})["period"]
            return sorted((r for r in self.rows if r["period"] == period), key=lambda r: (r["at"], r["entry_id"]))
        return []


class TwoChunks:
    """A warehouse whose finished statement keeps its second row in a second chunk (``broken``: unreadable)."""

    def __init__(self, columns: Sequence[str], rows: Sequence[Sequence[str | None]], *, broken: bool = False) -> None:
        self.columns, self.rows, self.broken = columns, rows, broken

    def execute_statement(self, **_: object) -> SimpleNamespace:
        return SimpleNamespace(
            statement_id="s1",
            status=SimpleNamespace(state="SUCCEEDED"),
            manifest=SimpleNamespace(schema=SimpleNamespace(columns=[SimpleNamespace(name=c) for c in self.columns])),
            result=SimpleNamespace(data_array=[self.rows[0]], next_chunk_index=1),
        )

    def get_statement_result_chunk_n(self, statement_id: str, chunk_index: int) -> SimpleNamespace:
        if self.broken:
            msg = f"statement {statement_id} was not found"
            raise LookupError(msg)
        return SimpleNamespace(data_array=[self.rows[chunk_index]], next_chunk_index=None)

    def runner(self) -> SqlRunner:
        return SqlRunner(SimpleNamespace(statement_execution=self), "wh1", parameter=lambda n, v: (n, v))


MILESTONES = [
    ["2026-01", name, "declare", "ana", str(at), "ok", f"e{at}", ""] for at, name in enumerate(("closed", "sent"))
]


def test_a_milestone_in_the_second_chunk_of_the_result_is_in_the_ledger() -> None:
    sql = TwoChunks([name for name, _ in COLUMNS], MILESTONES).runner()

    assert [e.milestone for e in DeltaMilestoneLedger(sql, TABLE).entries("2026-01")] == ["closed", "sent"]


def test_a_chunk_that_cannot_be_read_is_an_error_and_never_an_empty_ledger() -> None:
    sql = TwoChunks([name for name, _ in COLUMNS], MILESTONES, broken=True).runner()

    with pytest.raises(MonitorError, match="chunk 1 of its result could not be read"):
        DeltaMilestoneLedger(sql, TABLE).entries("2026-01")


def test_ensure_creates_an_append_only_table() -> None:
    sql = FakeSql()

    DeltaMilestoneLedger(sql, TABLE).ensure()

    assert sql.statements[0].startswith(f"CREATE TABLE IF NOT EXISTS {TABLE} (period STRING")
    assert sql.statements[0].endswith(f"USING delta TBLPROPERTIES ('{APPEND_ONLY}' = 'true')")
    assert sql.statements[1] == f"SHOW TBLPROPERTIES {TABLE} ('{APPEND_ONLY}')"


@pytest.mark.parametrize("value", ["false", "Table main.ops.milestones does not have property: delta.appendOnly"])
def test_ensure_refuses_an_existing_table_that_is_not_append_only(value: str) -> None:
    sql = FakeSql(value)

    with pytest.raises(ConfigError, match=r"without delta\.appendOnly"):
        DeltaMilestoneLedger(sql, TABLE).ensure()
    assert not any(s.startswith(("ALTER", "INSERT")) for s in sql.statements)


def test_entries_round_trip_and_undo_cancels() -> None:
    sql = FakeSql()
    ledger = DeltaMilestoneLedger(sql, TABLE)
    first = declare(ledger, "2026-11", "inputs-ready", author="ana", evidence="ok", apply=True, now=1.0).entry
    undo(ledger, "2026-11", "inputs-ready", author="bia", reason="wrong", apply=True, now=2.0)

    entries = ledger.entries("2026-11")

    assert entries[0] == first
    assert [e.action for e in entries] == ["declare", "undo"]
    assert standing(entries) == {}
    assert all(s.startswith(("CREATE", "SHOW", "INSERT", "SELECT")) for s in sql.statements)
    assert "CAST(:at AS DOUBLE)" in next(s for s in sql.statements if s.startswith("INSERT"))


def test_a_missing_table_holds_no_entries_so_a_preview_reads_nothing() -> None:
    ledger = DeltaMilestoneLedger(FakeSql(exists=False), TABLE)

    assert ledger.entries("2026-11") == []
    assert MilestoneGate(ledger, "2026-11", ("inputs-ready",)).missing() == ["inputs-ready"]


def test_another_read_error_is_raised() -> None:
    class Broken(FakeSql):
        def run(self, statement: str, params: Mapping[str, object] | None = None) -> Sequence[Mapping[str, Any]]:
            msg = f"PERMISSION_DENIED on {statement} {params}"
            raise RuntimeError(msg)

    with pytest.raises(RuntimeError, match="PERMISSION_DENIED"):
        DeltaMilestoneLedger(Broken(), TABLE).entries("2026-11")


@pytest.mark.parametrize("name", ["milestones", "main.ops", "delta.`relative/path`", "main.ops.t; DROP TABLE x"])
def test_a_bad_table_name_is_refused(name: str) -> None:
    with pytest.raises(ConfigError, match="milestone table"):
        DeltaMilestoneLedger(FakeSql(), name)


def _missing() -> str | None:
    pyspark = importlib.util.find_spec("pyspark")
    if pyspark is None or pyspark.origin is None or not (Path(pyspark.origin).parent / "jars").is_dir():
        return "classic pyspark is not installed (run with uv run --isolated --with pyspark==4.0.1)"
    if importlib.util.find_spec("delta") is None:
        return "delta-spark is not installed (run with --with delta-spark==4.0.0)"
    if shutil.which("java") is None:
        return "java is not on PATH"
    return None


@pytest.fixture(scope="module")
def milestones_delta_spark() -> Iterator[Any]:
    reason = _missing()
    if reason and os.environ.get("BRICKSMITH_REQUIRE_LOCAL_SPARK") == "true":
        pytest.fail(reason)
    if reason:
        pytest.skip(reason)
    delta = importlib.import_module("delta")  # optional, checked above
    sql = importlib.import_module("pyspark.sql")

    builder = (
        sql.SparkSession.builder.master("local[1]")
        .appName("bricksmith-milestones")
        .config("spark.ui.enabled", "false")
        .config("spark.sql.shuffle.partitions", "1")
        .config("spark.sql.extensions", "io.delta.sql.DeltaSparkSessionExtension")
        .config("spark.sql.catalog.spark_catalog", "org.apache.spark.sql.delta.catalog.DeltaCatalog")
    )
    session = delta.configure_spark_with_delta_pip(builder).getOrCreate()
    yield session
    session.stop()


def test_local_delta_rejects_updates_and_deletes(milestones_delta_spark: Any, tmp_path: Path) -> None:  # noqa: ANN401
    from bricksmith.runner.queue_delta import SparkStatements  # noqa: PLC0415

    sql = SparkStatements(milestones_delta_spark)
    table = f"delta.`{tmp_path / 'ledger'}`"
    ledger = DeltaMilestoneLedger(sql, table)
    declare(ledger, "2026-11", "inputs-ready", author="ana", evidence="ok", apply=True, now=1.0)

    for statement in (f"UPDATE {table} SET author = 'mallory'", f"DELETE FROM {table}"):  # noqa: S608
        with pytest.raises(Exception, match=r"(?i)append.?only"):
            sql.run(statement)

    assert [e.author for e in ledger.entries("2026-11")] == ["ana"]
    MilestoneGate(ledger, "2026-11", ("inputs-ready",)).require()


def test_local_delta_refuses_a_table_that_is_not_append_only(milestones_delta_spark: Any, tmp_path: Path) -> None:  # noqa: ANN401
    from bricksmith.runner.queue_delta import SparkStatements  # noqa: PLC0415

    table = f"delta.`{tmp_path / 'plain'}`"
    milestones_delta_spark.sql(f"CREATE TABLE {table} (period STRING) USING delta")

    with pytest.raises(ConfigError, match=r"without delta\.appendOnly"):
        DeltaMilestoneLedger(SparkStatements(milestones_delta_spark), table).ensure()
