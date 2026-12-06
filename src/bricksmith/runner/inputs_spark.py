"""Spark implementation of the input guard's inspector: existence plus one ``LIMIT 1`` probe, no row contents."""
# ruff: noqa: S608 - SQL is rendered from backtick-quoted identifiers and a validated ISO date

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

from bricksmith.runner.inputs import InputState
from bricksmith.storage.sql import quote

if TYPE_CHECKING:
    from collections.abc import Callable

_ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


class SparkInputInspector:
    """Tell whether a table exists and holds a row, optionally for one period slice."""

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

    def inspect(self, physical: str, *, column: str | None = None, value: str | None = None) -> InputState:
        """Return the state of ``physical``; a non-ISO ``value`` is ignored and the whole table is probed."""
        spark = self.spark
        if not spark.catalog.tableExists(physical):
            return InputState(exists=False)
        sql = f"SELECT 1 FROM {quote(physical)}"
        if column and value and _ISO_DATE.fullmatch(value):
            sql += f" WHERE {quote(column)} = DATE '{value}'"
        return InputState(exists=True, has_rows=bool(spark.sql(sql + " LIMIT 1").take(1)))
