"""The milestone ledger in an append-only Delta table, shared by everyone who declares a stage of a periodic run.

:class:`DeltaMilestoneLedger` implements :class:`bricksmith.runner.milestones.MilestoneLedger` with SQL statements and
named parameters over any runner with ``run(statement, params) -> rows`` (the monitoring ``SqlRunner`` on a warehouse,
or :class:`~bricksmith.runner.queue_delta.SparkStatements` over a Spark session whose catalog has Delta).

:meth:`DeltaMilestoneLedger.ensure` creates the table with ``delta.appendOnly = true``, so Delta itself rejects every
``UPDATE`` and ``DELETE`` on it. A table that already exists without that property is refused, never adopted or
altered: a ledger someone could rewrite proves nothing. Appending is a plain ``INSERT``.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from bricksmith.errors import ConfigError
from bricksmith.runner.milestones import MilestoneEntry

if TYPE_CHECKING:
    from collections.abc import Mapping
    from typing import Any

    from bricksmith.runner.queue_delta import Statements

#: The ledger table's columns and their SQL types, in order.
COLUMNS = (
    ("period", "STRING"),
    ("milestone", "STRING"),
    ("action", "STRING"),
    ("author", "STRING"),
    ("at", "DOUBLE"),
    ("evidence", "STRING"),
    ("entry_id", "STRING"),
    ("undoes", "STRING"),
)
#: The Delta table property that makes the table reject updates and deletes.
APPEND_ONLY = "delta.appendOnly"
_IDENT = r"`?[A-Za-z_][A-Za-z0-9_]*`?"
_TABLE = re.compile(rf"^{_IDENT}\.{_IDENT}\.{_IDENT}$")
_PATH = re.compile(r"^delta\.`/[^`\s]+`$")
_NOT_FOUND = re.compile(r"TABLE_OR_VIEW_NOT_FOUND|PATH_NOT_FOUND|DELTA_TABLE_NOT_FOUND|is not a Delta table|not found")


class DeltaMilestoneLedger:
    """The ledger entries in the Delta table ``catalog.schema.table`` or ``delta.`/absolute/path```."""

    def __init__(self, sql: Statements, table: str) -> None:
        """Bind the runner and the table; a name that is neither form is refused."""
        name = table.strip()
        if not (_TABLE.match(name) or _PATH.match(name)):
            msg = f"milestone table must be catalog.schema.table or delta.`/absolute/path`, got {table!r}"
            raise ConfigError(msg)
        self.sql, self.table = sql, name

    def ensure(self) -> None:
        """Create the append-only table when it does not exist; refuse an existing table that is not append-only."""
        columns = ", ".join(f"{name} {kind}" for name, kind in COLUMNS)
        self.sql.run(
            f"CREATE TABLE IF NOT EXISTS {self.table} ({columns}) USING delta TBLPROPERTIES ('{APPEND_ONLY}' = 'true')"
        )
        found = self.sql.run(f"SHOW TBLPROPERTIES {self.table} ('{APPEND_ONLY}')")
        value = next((str(r.get("value", "")) for r in found if str(r.get("key", "")) == APPEND_ONLY), "")
        if value.strip().lower() != "true":
            msg = (
                f"milestone table {self.table} exists without {APPEND_ONLY} = true, so its rows could be updated or "
                "deleted; use a new table or set the property on this one"
            )
            raise ConfigError(msg)

    def append(self, entry: MilestoneEntry) -> None:
        """Append ``entry`` with one ``INSERT``."""
        names = ", ".join(name for name, _ in COLUMNS)
        values = ", ".join(f"CAST(:{name} AS DOUBLE)" if kind == "DOUBLE" else f":{name}" for name, kind in COLUMNS)
        self.sql.run(f"INSERT INTO {self.table} ({names}) VALUES ({values})", entry.to_dict())  # noqa: S608

    def entries(self, period: str) -> list[MilestoneEntry]:
        """Return the period's entries in ledger order; a table that does not exist yet holds none."""
        statement = f"SELECT * FROM {self.table} WHERE period = :period ORDER BY at, entry_id"  # noqa: S608
        try:
            found = self.sql.run(statement, {"period": period})
        except Exception as error:
            if _NOT_FOUND.search(f"{type(error).__name__} {error}"):
                return []
            raise
        return [_entry(r) for r in found]


def _entry(data: Mapping[str, Any]) -> MilestoneEntry:
    return MilestoneEntry.from_dict({k: data.get(k) for k, _ in COLUMNS})


__all__ = ["APPEND_ONLY", "COLUMNS", "DeltaMilestoneLedger"]
