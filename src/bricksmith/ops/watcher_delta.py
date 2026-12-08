"""The watcher's state table in an append-only Delta table, one row per readiness transition.

:class:`DeltaStateStore` implements :class:`bricksmith.ops.watcher.ReadinessStateStore` with SQL statements and named
parameters over any runner with ``run(statement, params) -> rows`` (the monitoring ``SqlRunner`` on a warehouse, or
:class:`~bricksmith.runner.queue_delta.SparkStatements` over a Spark session whose catalog has Delta).

:meth:`DeltaStateStore.ensure` creates the table with ``delta.appendOnly = true``, so Delta itself rejects every
``UPDATE`` and ``DELETE`` on it: the history of transitions cannot be rewritten. A table that already exists without
that property is refused, never adopted or altered.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from bricksmith.errors import ConfigError
from bricksmith.ops.watcher import Transition, WatchScope

if TYPE_CHECKING:
    from collections.abc import Mapping
    from typing import Any

    from bricksmith.runner.queue_delta import Statements

#: The state table's columns and their SQL types, in order.
COLUMNS = (
    ("period", "STRING"),
    ("slice", "STRING"),
    ("state", "STRING"),
    ("previous", "STRING"),
    ("at", "DOUBLE"),
    ("evidence", "STRING"),
    ("transition_id", "STRING"),
)
#: The Delta table property that makes the table reject updates and deletes.
APPEND_ONLY = "delta.appendOnly"
_IDENT = r"`?[A-Za-z_][A-Za-z0-9_]*`?"
_TABLE = re.compile(rf"^{_IDENT}\.{_IDENT}\.{_IDENT}$")
_PATH = re.compile(r"^delta\.`/[^`\s]+`$")
_NOT_FOUND = re.compile(r"TABLE_OR_VIEW_NOT_FOUND|PATH_NOT_FOUND|DELTA_TABLE_NOT_FOUND|is not a Delta table|not found")


class DeltaStateStore:
    """The transitions in the Delta table ``catalog.schema.table`` or ``delta.`/absolute/path```."""

    def __init__(self, sql: Statements, table: str) -> None:
        """Bind the runner and the table; a name that is neither form is refused."""
        name = table.strip()
        if not (_TABLE.match(name) or _PATH.match(name)):
            msg = f"watcher state table must be catalog.schema.table or delta.`/absolute/path`, got {table!r}"
            raise ConfigError(msg)
        self.sql, self.table = sql, name

    def ensure(self) -> None:
        """Create the append-only table when it does not exist; refuse an existing table that is not append-only."""
        columns = ", ".join(f"`{name}` {kind}" for name, kind in COLUMNS)
        self.sql.run(
            f"CREATE TABLE IF NOT EXISTS {self.table} ({columns}) USING delta TBLPROPERTIES ('{APPEND_ONLY}' = 'true')"
        )
        found = self.sql.run(f"SHOW TBLPROPERTIES {self.table} ('{APPEND_ONLY}')")
        value = next((str(r.get("value", "")) for r in found if str(r.get("key", "")) == APPEND_ONLY), "")
        if value.strip().lower() != "true":
            msg = (
                f"watcher state table {self.table} exists without {APPEND_ONLY} = true, so its rows could be updated "
                "or deleted; use a new table or set the property on this one"
            )
            raise ConfigError(msg)

    def append(self, transition: Transition) -> None:
        """Append ``transition`` with one ``INSERT``."""
        names = ", ".join(f"`{name}`" for name, _ in COLUMNS)
        values = ", ".join(f"CAST(:{name} AS DOUBLE)" if kind == "DOUBLE" else f":{name}" for name, kind in COLUMNS)
        self.sql.run(f"INSERT INTO {self.table} ({names}) VALUES ({values})", transition.to_dict())  # noqa: S608

    def last(self, scope: WatchScope) -> Transition | None:
        """Return the scope's newest transition; a table that does not exist yet holds none."""
        statement = (
            f"SELECT * FROM {self.table} WHERE `period` = :period AND `slice` = :slice "  # noqa: S608
            "ORDER BY `at` DESC, `transition_id` DESC LIMIT 1"
        )
        rows = self._read(statement, {"period": scope.period, "slice": scope.slice})
        return rows[0] if rows else None

    def history(self, period: str, slice_: str | None = None) -> list[Transition]:
        """Return a period's transitions oldest first; ``slice_`` narrows to one slice."""
        narrow = "" if slice_ is None else " AND `slice` = :slice"
        statement = f"SELECT * FROM {self.table} WHERE `period` = :period{narrow} ORDER BY `at`, `transition_id`"  # noqa: S608
        params: dict[str, object] = {"period": period}
        if slice_ is not None:
            params["slice"] = slice_
        return self._read(statement, params)

    def _read(self, statement: str, params: Mapping[str, object]) -> list[Transition]:
        try:
            found = self.sql.run(statement, params)
        except Exception as error:
            if _NOT_FOUND.search(f"{type(error).__name__} {error}"):
                return []
            raise
        return [_transition(r) for r in found]


def _transition(data: Mapping[str, Any]) -> Transition:
    return Transition.from_dict({k: data.get(k) for k, _ in COLUMNS})


__all__ = ["APPEND_ONLY", "COLUMNS", "DeltaStateStore"]
