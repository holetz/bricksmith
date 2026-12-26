"""The settings table over a warehouse: read its rows (none while it does not exist), append one change.

:class:`SettingsOperations` holds an injected SQL runner (``run(statement, params) -> rows``, see
:mod:`bricksmith.monitor.stability.sql`) and the table's three-part name. The rules of a change — validation, the
relax-or-tighten classification, approvals — live in :mod:`bricksmith.monitor.settings`; this layer only moves rows.
Every value travels as a named parameter and only the validated table name is part of a statement.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from bricksmith.monitor.errors import MonitorError
from bricksmith.monitor.operations import SeriesRead, newest_periods
from bricksmith.monitor.settings import SETTINGS_COLUMNS, SETTINGS_SCHEMA, table_missing
from bricksmith.monitor.stability.sql import write_row

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from bricksmith.monitor.operations import Sql

_TABLE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*){2}$")
_LIMIT = 10000


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def settings_table(name: str) -> str:
    """Return ``name`` when it is a plain ``catalog.schema.table``; refuse anything else."""
    if not isinstance(name, str) or not _TABLE.match(name):
        msg = f"monitoring settings: the table must be catalog.schema.table_name, got {name!r}"
        raise MonitorError(msg)
    return name


def create_statement(table: str) -> str:
    """Return the ``CREATE TABLE IF NOT EXISTS`` statement of the settings table."""
    columns = ", ".join(f"`{c}` {SETTINGS_SCHEMA[c]}" for c in SETTINGS_COLUMNS)
    return f"CREATE TABLE IF NOT EXISTS {settings_table(table)} ({columns})"


def _missing(error: MonitorError) -> bool:
    """Tell whether a statement failed because the table does not exist yet."""
    return table_missing(error.message)


class SettingsOperations:
    """Read and append the rows of one settings table through a warehouse.

    A write to a table that does not exist yet creates it and writes again; a read before it finds no rows. Nothing
    runs DDL while the table exists, so a viewer needs only ``SELECT`` on it and an operator ``MODIFY``.
    """

    def __init__(self, sql: Sql, table: str, *, now: Callable[[], str] = _now) -> None:
        """Bind the SQL runner, the validated table name and a clock."""
        self.sql, self.table, self.now = sql, settings_table(table), now

    def create(self) -> None:
        """Create the table when it does not exist."""
        self.sql.run(create_statement(self.table), {})

    def rows(self, monitor: str | None = None, entity: str | None = None) -> list[dict[str, Any]]:
        """Return the rows of one monitor and entity (or all), oldest first; none while the table does not exist.

        A table longer than one read keeps its newest rows; :meth:`read` also says where it then starts.
        """
        return self.read(monitor, entity).points

    def read(self, monitor: str | None = None, entity: str | None = None) -> SeriesRead:
        """Return the newest rows, oldest first, with their first ``created_at`` when older ones were left out."""
        where = {k: v for k, v in (("monitor", monitor), ("entity", entity)) if v}
        clauses = " AND ".join(f"`{c}` = :{c}" for c in where)
        text = (
            f"SELECT {', '.join(f'`{c}`' for c in SETTINGS_COLUMNS)} FROM {self.table}"  # noqa: S608 - validated name
            + (f" WHERE {clauses}" if clauses else "")
            + f" ORDER BY `created_at` DESC, `change_id` DESC LIMIT {_LIMIT + 1}"
        )
        try:
            found = self.sql.run(text, where)
        except MonitorError as error:
            if _missing(error):
                return SeriesRead([])
            raise
        return newest_periods(found, "created_at", _LIMIT)

    def append(self, row: Mapping[str, Any]) -> dict[str, Any]:
        """Append one settings row (built by :mod:`bricksmith.monitor.settings`); the first write creates the table."""
        statement, params = write_row(self.table, row, SETTINGS_COLUMNS)
        statement = statement.replace(":effective_from", "CAST(:effective_from AS DATE)")
        try:
            self.sql.run(statement, params)
        except MonitorError as error:
            if not _missing(error):
                raise
            self.create()
            self.sql.run(statement, params)
        return dict(row)


__all__ = ["SettingsOperations", "create_statement", "settings_table"]
