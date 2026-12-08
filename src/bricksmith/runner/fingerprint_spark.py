"""The Spark source of input fingerprints: a Delta table's newest data commit and, when cheap, its partition counts.

The version is the timestamp of the newest data commit in ``DESCRIBE HISTORY`` (every rewrite adds one). A table with
one partition column and at most :data:`~bricksmith.runner.fingerprint.MAX_PARTITIONS` distinct values also gets the
row count of each value, one aggregate over the partition column; any failure there leaves the counts out and keeps
the version. A table that does not exist is ``missing``; one that exists but has no readable history (a view, a
foreign table) is ``unreadable``, which a later comparison always lists.
"""
# ruff: noqa: S608 - SQL is rendered from backtick-quoted identifiers

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from bricksmith.runner.fingerprint import MAX_PARTITIONS, MISSING, OK, UNREADABLE, InputFingerprint
from bricksmith.storage.provenance import read_history
from bricksmith.storage.sql import quote

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

#: How many commits to read when looking for the newest data one.
HISTORY_WINDOW = 25


class SparkFingerprintSource:
    """Fingerprint tables through a Spark session; it only reads."""

    def __init__(self, spark: Any | Callable[[], Any]) -> None:  # noqa: ANN401 - session or factory
        """Keep the session, or a zero-argument factory called on first use; nothing runs here."""
        self._source = spark

    @property
    def spark(self) -> Any:  # noqa: ANN401 - Spark session
        """Return the session, creating it from the factory on first use."""
        source = self._source
        if callable(source) and not hasattr(source, "sql"):
            source = self._source = source()
        return source

    def fingerprint(self, physical: str) -> InputFingerprint:
        """Return the fingerprint of ``physical``."""
        spark = self.spark
        if not spark.catalog.tableExists(physical):
            return InputFingerprint(physical, state=MISSING)
        newest = next((e for e in read_history(spark, physical, limit=HISTORY_WINDOW) if e.data), None)
        if newest is None or newest.time is None:
            return InputFingerprint(physical, state=UNREADABLE)
        return InputFingerprint(physical, newest.time.isoformat(), self._partitions(physical), OK)

    def _partitions(self, physical: str) -> Mapping[str, int]:
        """Return each partition value's row count, or nothing when there is not exactly one cheap column."""
        spark = self.spark
        try:
            detail = spark.sql(f"DESCRIBE DETAIL {quote(physical)}").collect()
            columns = list(detail[0]["partitionColumns"] or ()) if detail else []
            if len(columns) != 1:
                return {}
            column = quote(str(columns[0]))
            table, cap = quote(physical), MAX_PARTITIONS + 1
            query = f"SELECT {column} AS value, COUNT(*) AS n FROM {table} GROUP BY {column} LIMIT {cap}"
            rows = spark.sql(query).collect()
        except Exception:  # noqa: BLE001 - counts are an extra; the version stands without them
            return {}
        if len(rows) > MAX_PARTITIONS:
            return {}
        return {str(row["value"]): int(row["n"]) for row in rows}
