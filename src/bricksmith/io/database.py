"""Database introspection and guarded maintenance over DB-API connections.

A :class:`DatabaseConnector` answers whether a table exists, which columns it has, and deletes the
rows that match an equality condition. :class:`~bricksmith.io.sql.SqlConnector` implements it; the
queries per dialect live here and take an already open connection, so they never open, commit or
close anything themselves.

Two dialects ship: ``sqlite`` (the catalog table and the table-info pragma) and ``ansi``
(``information_schema``, used by PostgreSQL and most servers).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

from bricksmith.errors import ValidationError

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

DIALECTS = ("ansi", "sqlite")
_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)?")


def quote_identifier(name: str) -> str:
    """Return ``name`` (``table`` or ``schema.table``) double-quoted; anything else is rejected."""
    if not _IDENT.fullmatch(name):
        msg = f"{name!r} is not a plain identifier (letters, digits, underscore, optional schema prefix)"
        raise ValidationError(msg)
    return ".".join(f'"{part}"' for part in name.split("."))


def split_table(name: str) -> tuple[str | None, str]:
    """Split a validated ``schema.table`` (or ``table``) into its schema (or ``None``) and table."""
    quote_identifier(name)
    schema, _, table = name.rpartition(".")
    return schema or None, table


@dataclass(frozen=True)
class ColumnInfo:
    """One column of a table: its name, the type the database declares and whether it accepts null."""

    name: str
    type: str
    nullable: bool


@runtime_checkable
class DatabaseConnector(Protocol):
    """What a connector to an external database answers besides reading and writing rows."""

    def table_exists(self, table: str) -> bool:
        """Whether ``table`` (``table`` or ``schema.table``) exists."""
        ...

    def columns(self, table: str) -> tuple[ColumnInfo, ...]:
        """Return the columns of ``table`` in their declared order; empty when the table does not exist."""
        ...

    def delete_where(self, table: str, equals: Mapping[str, object]) -> int:
        """Delete the rows whose columns equal every value in ``equals``; return how many went."""
        ...


def infer_dialect(driver: Callable[..., Any]) -> str:
    """Return ``sqlite`` for the standard library driver and ``ansi`` for anything else."""
    module = getattr(driver, "__module__", None) or ""
    return "sqlite" if module.split(".")[0] in {"sqlite3", "_sqlite3"} else "ansi"


def check_dialect(dialect: str) -> str:
    """Return ``dialect`` when it is one bricksmith knows; refuse anything else."""
    if dialect not in DIALECTS:
        msg = f"dialect must be one of {list(DIALECTS)}, got {dialect!r}"
        raise ValidationError(msg)
    return dialect


def _fetch(conn: Any, sql: str, args: list[object]) -> list[tuple[object, ...]]:  # noqa: ANN401 - DB-API connection
    cursor = conn.cursor()
    try:
        cursor.execute(sql, args)
        return [tuple(row) for row in cursor.fetchall()]
    finally:
        cursor.close()


def read_columns(conn: Any, dialect: str, table: str, placeholder: str) -> tuple[ColumnInfo, ...]:  # noqa: ANN401
    """Read the columns of ``table`` through ``conn`` in ``dialect``; empty when the table is absent."""
    schema, name = split_table(table)
    if dialect == "sqlite":
        prefix = f'"{schema}".' if schema else ""
        rows = _fetch(conn, f'PRAGMA {prefix}table_info("{name}")', [])
        # table_info rows: (cid, name, type, notnull, default, pk)
        return tuple(ColumnInfo(str(r[1]), str(r[2] or ""), not r[3] and not r[5]) for r in rows)
    where = "table_schema = " + (placeholder if schema else "current_schema()")
    args: list[object] = [schema] if schema else []
    sql = (
        "SELECT column_name, data_type, is_nullable FROM information_schema.columns "  # noqa: S608 - fixed text
        f"WHERE {where} AND table_name = {placeholder} ORDER BY ordinal_position"
    )
    rows = _fetch(conn, sql, [*args, name])
    return tuple(ColumnInfo(str(r[0]), str(r[1]), str(r[2]).upper() == "YES") for r in rows)


def has_table(conn: Any, dialect: str, table: str, placeholder: str) -> bool:  # noqa: ANN401
    """Whether ``table`` exists (a table or a view) through ``conn`` in ``dialect``."""
    schema, name = split_table(table)
    if dialect == "sqlite":
        catalog = f'"{schema}".sqlite_master' if schema else "sqlite_master"
        sql = f"SELECT 1 FROM {catalog} WHERE type IN ('table', 'view') AND name = {placeholder}"  # noqa: S608
        return bool(_fetch(conn, sql, [name]))
    where = "table_schema = " + (placeholder if schema else "current_schema()")
    args: list[object] = [schema] if schema else []
    sql = f"SELECT 1 FROM information_schema.tables WHERE {where} AND table_name = {placeholder}"  # noqa: S608
    return bool(_fetch(conn, sql, [*args, name]))


def delete_statement(table: str, equals: Mapping[str, object], placeholder: str) -> tuple[str, list[object]]:
    """Build the ``DELETE`` for ``equals``; an empty condition is refused so no call empties a table."""
    if not equals:
        msg = "delete_where needs at least one column condition; it never deletes a whole table"
        raise ValidationError(msg)
    conditions: list[str] = []
    args: list[object] = []
    for column, value in equals.items():
        quoted = quote_identifier(column)
        if value is None:
            conditions.append(f"{quoted} IS NULL")
        else:
            conditions.append(f"{quoted} = {placeholder}")
            args.append(value)
    return f"DELETE FROM {quote_identifier(table)} WHERE {' AND '.join(conditions)}", args  # noqa: S608
