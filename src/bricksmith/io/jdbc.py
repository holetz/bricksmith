"""A Spark JDBC read split into bounded partitions.

:class:`SparkJdbcSource` builds the options of ``spark.read.format("jdbc")``: the URL, the table,
the fetch size, the driver properties (``user``, ``password``, ``driver``...) and, with a
:class:`JdbcPartitioning`, the partition column, its bounds and the partition count. Bounds are
given, or read as ``MIN``/``MAX`` of the column through a DB-API :class:`SqlConnector`.

Secret references (``secret:<scope>/<key>``) in the URL or the properties are resolved only when
the options are built and never appear in :meth:`SparkJdbcSource.describe` or in an error. Spark
is never imported here: the caller passes its session, and its compute must carry the JDBC driver.
"""

from __future__ import annotations

import contextlib
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from bricksmith.errors import ValidationError
from bricksmith.io.contracts import classify
from bricksmith.io.database import quote_identifier
from bricksmith.io.errors import IoError
from bricksmith.io.secrets import Redactor, describe_params, is_ref, resolve_params

if TYPE_CHECKING:
    from collections.abc import Mapping

    from bricksmith.io.secrets import SecretResolver
    from bricksmith.io.sql import SqlConnector

type Bound = int | float | str


@dataclass(frozen=True)
class JdbcPartitioning:
    """Split a read on ``column`` into ``partitions`` ranges between ``lower`` and ``upper``.

    Leave both bounds out to read them from the database; Spark still returns every row, the bounds
    only decide the stride of the ranges.
    """

    column: str
    partitions: int
    lower: Bound | None = None
    upper: Bound | None = None

    def __post_init__(self) -> None:
        """Validate the column, the count and the bounds pair."""
        if "." in self.column:
            msg = f"partition column {self.column!r} must be a bare column name"
            raise ValidationError(msg)
        quote_identifier(self.column)
        if isinstance(self.partitions, bool) or not isinstance(self.partitions, int) or self.partitions < 1:
            msg = f"partitions must be a positive integer, got {self.partitions!r}"
            raise ValidationError(msg)
        if (self.lower is None) != (self.upper is None):
            msg = "give both lower and upper bounds, or neither to read them from the database"
            raise ValidationError(msg)

    @property
    def bounded(self) -> bool:
        """Whether both bounds were given."""
        return self.lower is not None


def column_bounds(connector: SqlConnector, table: str, column: str) -> tuple[Bound, Bound]:
    """Return ``(MIN, MAX)`` of ``column`` in ``table``; an empty table (no non-null value) is refused."""
    sql = f"SELECT MIN({quote_identifier(column)}), MAX({quote_identifier(column)}) FROM {quote_identifier(table)}"  # noqa: S608 - identifiers validated and quoted
    conn = connector.connect()
    try:
        cursor = conn.cursor()
        try:
            cursor.execute(sql, [])
            row = cursor.fetchone()
        finally:
            cursor.close()
        conn.commit()
    except IoError:
        raise
    except Exception as error:  # noqa: BLE001 - every driver error becomes a classified IoError
        raise classify(error, connector.redactor.scrub) from None
    finally:
        with contextlib.suppress(Exception):  # closing a broken connection is best effort
            conn.close()
    if row is None or row[0] is None or row[1] is None:
        msg = f"{table}.{column} has no values to bound a partitioned read; give the bounds explicitly"
        raise ValidationError(msg)
    return _bound(row[0]), _bound(row[1])


def _bound(value: object) -> Bound:
    if isinstance(value, bool):
        msg = "a boolean column cannot bound a partitioned read"
        raise ValidationError(msg)
    if isinstance(value, int | float | str):
        return value
    return str(value)  # dates and timestamps: Spark parses their ISO text


class SparkJdbcSource:
    """A table read through Spark's JDBC data source, optionally in bounded partitions."""

    def __init__(  # noqa: PLR0913 - one keyword per read setting
        self,
        url: str,
        table: str,
        *,
        partitioning: JdbcPartitioning | None = None,
        properties: Mapping[str, object] | None = None,
        fetch_size: int = 1000,
        bounds_from: SqlConnector | None = None,
        resolver: SecretResolver | None = None,
        redactor: Redactor | None = None,
    ) -> None:
        """Read ``table`` (``table`` or ``schema.table``) at the JDBC ``url`` with driver ``properties``.

        Without explicit bounds, ``bounds_from`` (a connector to the same database) reads them.
        """
        quote_identifier(table)
        if fetch_size < 1:
            msg = f"fetch_size must be positive, got {fetch_size}"
            raise ValidationError(msg)
        if partitioning is not None and not partitioning.bounded and bounds_from is None:
            msg = "a partitioned read without bounds needs bounds_from to read them"
            raise ValidationError(msg)
        self.url = url
        self.table = table
        self.partitioning = partitioning
        self.fetch_size = fetch_size
        self._properties = dict(properties or {})
        self._bounds_from = bounds_from
        self._resolver = resolver
        self.redactor = redactor or Redactor()

    def bounds(self) -> tuple[Bound, Bound] | None:
        """Return the partition bounds (given or read), or ``None`` for an unpartitioned read."""
        part = self.partitioning
        if part is None:
            return None
        if part.lower is not None and part.upper is not None:
            return part.lower, part.upper
        if self._bounds_from is None:  # pragma: no cover - refused in __init__
            msg = "no bounds and no connector to read them"
            raise ValidationError(msg)
        return column_bounds(self._bounds_from, self.table, part.column)

    def options(self) -> dict[str, str]:
        """Return the reader options with secrets resolved; never log or report the result."""
        resolved = resolve_params({"url": self.url, **self._properties}, self._resolver, self.redactor)
        options = {name: str(value) for name, value in resolved.items()}
        options["dbtable"] = self.table
        options["fetchsize"] = str(self.fetch_size)
        bounds = self.bounds()
        if self.partitioning is not None and bounds is not None:
            options |= {
                "partitionColumn": self.partitioning.column,
                "lowerBound": str(bounds[0]),
                "upperBound": str(bounds[1]),
                "numPartitions": str(self.partitioning.partitions),
            }
        return options

    def read(self, spark: Any) -> Any:  # noqa: ANN401 - a Spark session and DataFrame have no stdlib type
        """Return ``spark.read.format("jdbc")`` loaded with :meth:`options`; failures are classified and scrubbed."""
        options = self.options()
        try:
            return spark.read.format("jdbc").options(**options).load()
        except Exception as error:  # noqa: BLE001 - every reader error becomes a classified IoError
            raise classify(error, self.redactor.scrub) from None

    def describe(self) -> dict[str, object]:
        """Return a secret-free description for reports."""
        part = self.partitioning
        return {
            "url": "<secret-ref>" if is_ref(self.url) else self.url,
            "table": self.table,
            "properties": describe_params(self._properties),
            "fetch_size": self.fetch_size,
            "partitioning": None
            if part is None
            else {"column": part.column, "partitions": part.partitions, "lower": part.lower, "upper": part.upper},
        }
