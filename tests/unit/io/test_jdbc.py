"""Option building, bounds and secret handling of ``SparkJdbcSource`` with a recording fake session."""

from __future__ import annotations

import sqlite3
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.errors import ValidationError
from bricksmith.io import JdbcPartitioning, SecretRef, SparkJdbcSource, SqlConnector
from bricksmith.io.errors import IoError
from bricksmith.io.jdbc import column_bounds

if TYPE_CHECKING:
    from pathlib import Path

URL = "jdbc:postgresql://db.example.test:5432/depot"
TOKEN = "pw-0451-synthetic"  # noqa: S105 - synthetic


class FakeReader:
    """Record what a JDBC read would receive, and fail on demand."""

    def __init__(self, failure: str | None = None) -> None:
        self.calls: list[tuple[str, object]] = []
        self.failure = failure

    @property
    def read(self) -> FakeReader:
        return self

    def format(self, name: str) -> FakeReader:
        self.calls.append(("format", name))
        return self

    def options(self, **options: str) -> FakeReader:
        self.calls.append(("options", options))
        return self

    def load(self) -> str:
        if self.failure:
            raise RuntimeError(self.failure)
        return "frame"


def _readings(tmp_path: Path, values: list[int | None]) -> SqlConnector:
    path = str(tmp_path / "depot.db")
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE readings (id INTEGER, taken TEXT)")
    conn.executemany("INSERT INTO readings VALUES (?, ?)", [(v, f"2026-01-{i + 1:02d}") for i, v in enumerate(values)])
    conn.commit()
    conn.close()
    return SqlConnector(sqlite3.connect, {"database": path})


def _resolver(ref: SecretRef) -> str:
    return TOKEN if ref == SecretRef("depot", "pw") else ""


def test_partitioned_read_with_explicit_bounds() -> None:
    source = SparkJdbcSource(
        URL,
        "ops.readings",
        partitioning=JdbcPartitioning("id", 8, lower=1, upper=80_000),
        properties={"user": "reader", "driver": "org.postgresql.Driver"},
        fetch_size=5000,
    )
    spark = FakeReader()
    assert source.read(spark) == "frame"
    assert spark.calls == [
        ("format", "jdbc"),
        (
            "options",
            {
                "url": URL,
                "user": "reader",
                "driver": "org.postgresql.Driver",
                "dbtable": "ops.readings",
                "fetchsize": "5000",
                "partitionColumn": "id",
                "lowerBound": "1",
                "upperBound": "80000",
                "numPartitions": "8",
            },
        ),
    ]


def test_bounds_are_read_from_the_connector(tmp_path: Path) -> None:
    connector = _readings(tmp_path, [40, 7, None, 93, 12])
    assert column_bounds(connector, "readings", "id") == (7, 93)
    assert column_bounds(connector, "readings", "taken") == ("2026-01-01", "2026-01-05")
    source = SparkJdbcSource(URL, "readings", partitioning=JdbcPartitioning("id", 4), bounds_from=connector)
    options = source.options()
    assert (options["lowerBound"], options["upperBound"], options["numPartitions"]) == ("7", "93", "4")


def test_unpartitioned_read_has_no_partition_options() -> None:
    options = SparkJdbcSource(URL, "readings").options()
    assert options == {"url": URL, "dbtable": "readings", "fetchsize": "1000"}
    assert SparkJdbcSource(URL, "readings").bounds() is None


def test_an_empty_column_cannot_bound_a_read(tmp_path: Path) -> None:
    connector = _readings(tmp_path, [None, None])
    source = SparkJdbcSource(URL, "readings", partitioning=JdbcPartitioning("id", 2), bounds_from=connector)
    with pytest.raises(ValidationError, match="no values to bound"):
        source.options()


@pytest.mark.parametrize(
    ("kwargs", "match"),
    [
        ({"column": "id", "partitions": 0}, "positive integer"),
        ({"column": "id", "partitions": True}, "positive integer"),
        ({"column": "id", "partitions": 2, "lower": 1}, "both lower and upper"),
        ({"column": "t.id", "partitions": 2}, "bare column"),
        ({"column": "id; --", "partitions": 2}, "identifier"),
    ],
)
def test_partitioning_is_validated(kwargs: dict[str, Any], match: str) -> None:
    with pytest.raises(ValidationError, match=match):
        JdbcPartitioning(**kwargs)


def test_source_settings_are_validated() -> None:
    with pytest.raises(ValidationError, match="bounds_from"):
        SparkJdbcSource(URL, "readings", partitioning=JdbcPartitioning("id", 2))
    with pytest.raises(ValidationError, match="fetch_size"):
        SparkJdbcSource(URL, "readings", fetch_size=0)
    with pytest.raises(ValidationError, match="identifier"):
        SparkJdbcSource(URL, "(SELECT 1) AS q")


def test_secrets_resolve_late_and_never_leak() -> None:
    source = SparkJdbcSource(
        URL, "readings", properties={"user": "reader", "password": "secret:depot/pw"}, resolver=_resolver
    )
    described = source.describe()
    assert TOKEN not in repr(described)
    assert described["properties"] == {"password": "<secret-ref>", "user": "reader"}
    assert source.options()["password"] == TOKEN
    with pytest.raises(IoError) as caught:
        source.read(FakeReader(failure=f"login refused for password {TOKEN}"))
    assert TOKEN not in str(caught.value)
    assert "login refused" in str(caught.value)


def test_a_secret_url_is_masked_and_needs_a_resolver() -> None:
    source = SparkJdbcSource("secret:depot/url", "readings")
    assert source.describe()["url"] == "<secret-ref>"
    with pytest.raises(IoError, match="no secret resolver"):
        source.options()
