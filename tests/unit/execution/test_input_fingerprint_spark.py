"""The Spark fingerprint source: the newest data commit is the version, partition counts when cheap."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from bricksmith.runner.fingerprint import MAX_PARTITIONS, MISSING, OK, UNREADABLE
from bricksmith.runner.fingerprint_spark import SparkFingerprintSource

WHEN = datetime(2026, 3, 2, 8, 0, tzinfo=UTC)


class Result:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.rows = rows

    def collect(self) -> list[dict[str, Any]]:
        return self.rows


class Catalog:
    def __init__(self, tables: set[str]) -> None:
        self.tables = tables

    def tableExists(self, name: str) -> bool:  # noqa: N802 - the Spark API's name
        return name in self.tables


class Spark:
    def __init__(
        self, *, history: list[dict[str, Any]], partitions: list[str], counts: list[dict[str, Any]], fail: bool = False
    ) -> None:
        self.catalog = Catalog({"t"})
        self.history, self.partitions, self.counts, self.fail, self.statements = history, partitions, counts, fail, []

    def sql(self, statement: str) -> Result:
        self.statements.append(statement)
        if statement.startswith("DESCRIBE HISTORY"):
            return Result(self.history)
        if statement.startswith("DESCRIBE DETAIL"):
            return Result([{"partitionColumns": self.partitions}])
        if self.fail:
            msg = "boom"
            raise RuntimeError(msg)
        return Result(self.counts)


def commit(operation: str, when: datetime = WHEN) -> dict[str, Any]:
    return {"timestamp": when, "operation": operation, "userMetadata": None}


def test_the_version_is_the_newest_data_commit_not_a_metadata_one() -> None:
    later = datetime(2026, 3, 3, tzinfo=UTC)
    spark = Spark(history=[commit("OPTIMIZE", later), commit("WRITE", WHEN)], partitions=[], counts=[])

    found = SparkFingerprintSource(spark).fingerprint("t")

    assert found.state == OK
    assert found.version == WHEN.isoformat()
    assert found.partitions == {}


def test_a_table_with_one_partition_column_records_each_value_count() -> None:
    counts = [{"value": "2026-01-31", "n": 3}, {"value": "2026-02-28", "n": 4}]
    spark = Spark(history=[commit("WRITE")], partitions=["closing"], counts=counts)

    found = SparkFingerprintSource(spark).fingerprint("t")

    assert found.partitions == {"2026-01-31": 3, "2026-02-28": 4}
    assert "GROUP BY `closing`" in spark.statements[-1]


def test_more_than_one_partition_column_records_no_counts() -> None:
    spark = Spark(history=[commit("WRITE")], partitions=["a", "b"], counts=[])

    assert SparkFingerprintSource(spark).fingerprint("t").partitions == {}


def test_too_many_partition_values_record_no_counts() -> None:
    counts = [{"value": str(i), "n": 1} for i in range(MAX_PARTITIONS + 1)]
    spark = Spark(history=[commit("WRITE")], partitions=["c"], counts=counts)

    assert SparkFingerprintSource(spark).fingerprint("t").partitions == {}


def test_a_failing_count_keeps_the_version() -> None:
    spark = Spark(history=[commit("WRITE")], partitions=["c"], counts=[], fail=True)

    found = SparkFingerprintSource(spark).fingerprint("t")

    assert found.state == OK
    assert found.version == WHEN.isoformat()
    assert found.partitions == {}


def test_a_table_that_does_not_exist_is_missing() -> None:
    spark = Spark(history=[], partitions=[], counts=[])

    assert SparkFingerprintSource(spark).fingerprint("gone").state == MISSING


def test_a_table_without_readable_history_is_unreadable() -> None:
    spark = Spark(history=[], partitions=[], counts=[])

    assert SparkFingerprintSource(spark).fingerprint("t").state == UNREADABLE


def test_the_session_factory_runs_on_first_use() -> None:
    calls: list[int] = []
    spark = Spark(history=[commit("WRITE")], partitions=[], counts=[])

    def factory() -> Spark:
        calls.append(1)
        return spark

    source = SparkFingerprintSource(factory)
    assert calls == []
    source.fingerprint("t")
    assert calls == [1]
