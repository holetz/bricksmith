"""The settings table over a warehouse: read its rows (none while it does not exist), append one change.

:class:`SettingsOperations` holds an injected SQL runner (``run(statement, params) -> rows``, see
:mod:`bricksmith.monitor.stability.sql`) and the table's three-part name. The rules of a change — validation, the
relax-or-tighten classification, approvals — live in :mod:`bricksmith.monitor.settings`; this layer only moves rows.
The table only grows, so what is in effect and what waits are asked of it by what they are, never looked for among the
newest rows. Each read keeps a bound and says when it reached it.
Every value travels as a named parameter and only the validated table name is part of a statement.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from bricksmith.monitor.errors import MonitorError
from bricksmith.monitor.operations import SeriesRead, newest_periods
from bricksmith.monitor.settings import (
    APPROVED,
    IN_FORCE,
    PROPOSED,
    REJECTED,
    SETTINGS_COLUMNS,
    SETTINGS_SCHEMA,
    day_of,
    table_missing,
)
from bricksmith.monitor.stability.sql import write_row

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from bricksmith.monitor.operations import Sql

_TABLE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*){2}$")
_LIMIT = 10000
_COLUMNS = ", ".join(f"`{c}`" for c in SETTINGS_COLUMNS)
_NEWEST_FIRST = "ORDER BY `created_at` DESC, `change_id` DESC"  # the order of the fold, newest first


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

    def read(self, monitor: str | None = None, entity: str | None = None, *, limit: int = _LIMIT) -> SeriesRead:
        """Return the newest rows, oldest first, with their first ``created_at`` when older ones were left out.

        Every row up to the bound is returned, whatever its instant; ``partial`` says the first instant has more rows.
        This is the history. What is in effect or waits is asked by :meth:`in_force` and :meth:`open_proposals`: a row
        that decides either may be older than every row here.
        """
        where = {k: v for k, v in (("monitor", monitor), ("entity", entity)) if v}
        most = min(limit, _LIMIT)
        rows = self._select(self.table, [f"`{c}` = :{c}" for c in where], where, most + 1)
        kept = rows[:most][::-1]
        if len(rows) <= most:
            return SeriesRead(kept)
        since = str(kept[0]["created_at"])
        return SeriesRead(kept, since, partial=rows[most]["created_at"] == kept[0]["created_at"])

    def in_force(self, monitor: str, entity: str, on: str) -> SeriesRead:
        """Return the row in effect on the date ``on`` of each parameter of one entity, however old, oldest first.

        They are the rows :func:`bricksmith.monitor.settings.effective` finds over the whole table. Past the limit the
        parameters changed last are kept, and the read says from when.
        """
        states = ", ".join(f"'{s}'" for s in IN_FORCE)
        ranked = (
            f"(SELECT {_COLUMNS},"  # noqa: S608 - validated name
            f" row_number() OVER (PARTITION BY `kind`, coalesce(`key`, '') {_NEWEST_FIRST}) AS `place`"
            f" FROM {self.table} WHERE `monitor` = :monitor AND `entity` = :entity AND `state` IN ({states})"
            " AND (`effective_from` IS NULL OR date(`effective_from`) <= date(:day))) AS `ranked`"
        )
        params = {"monitor": monitor, "entity": entity, "day": day_of(on, "the date")}
        return self._newest(ranked, ["`place` = 1"], params)

    def open_proposals(
        self, monitor: str | None = None, entity: str | None = None, *, change_id: str | None = None
    ) -> SeriesRead:
        """Return the proposals no approved or rejected row refers to, however old, oldest first.

        They are the rows :func:`bricksmith.monitor.settings.pending` finds over the whole table; ``change_id`` asks for
        one of them. Past the limit the newest ones are kept, and the read says from when.
        """
        where = {k: v for k, v in (("monitor", monitor), ("entity", entity), ("change_id", change_id)) if v is not None}
        undecided = (
            f"NOT EXISTS (SELECT 1 FROM {self.table} AS `decision`"  # noqa: S608 - validated name
            f" WHERE `decision`.`refers_to` = `proposal`.`change_id`"
            f" AND `decision`.`state` IN ('{APPROVED}', '{REJECTED}'))"
        )
        clauses = [f"`state` = '{PROPOSED}'", *(f"`{c}` = :{c}" for c in where), undecided]
        return self._newest(f"{self.table} AS `proposal`", clauses, where)

    def newest_of(self, monitor: str, entity: str, kind: str, key: str) -> dict[str, Any] | None:
        """Return the newest row of any state of one parameter, or ``None``: the version a change must have seen."""
        where = {"monitor": monitor, "entity": entity, "kind": kind, "key": key}
        clauses = ["`monitor` = :monitor", "`entity` = :entity", "`kind` = :kind", "coalesce(`key`, '') = :key"]
        found = self._select(self.table, clauses, where, 1)
        return found[0] if found else None

    def _newest(self, source: str, clauses: list[str], params: dict[str, str], limit: int = _LIMIT) -> SeriesRead:
        """Return the newest rows of ``source``, oldest first, and where they start when older ones were left out."""
        most = min(limit, _LIMIT)
        return newest_periods(self._select(source, clauses, params, most + 1), "created_at", most)

    def _select(self, source: str, clauses: list[str], params: dict[str, str], limit: int) -> list[dict[str, Any]]:
        """Return at most ``limit`` rows, newest first; none while the table does not exist."""
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        text = f"SELECT {_COLUMNS} FROM {source}{where} {_NEWEST_FIRST} LIMIT {limit}"  # noqa: S608 - validated name
        try:
            return self.sql.run(text, params)
        except MonitorError as error:
            if _missing(error):
                return []
            raise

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
