"""Small, pure SQL rendering helpers: identifiers, literals and predicates."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from bricksmith.storage.spec import Column, ForeignKey, MetricViewSpec, TableDefinition, WriteSpec

METRIC_VIEW_VERSION = "1.1"

INPUT = "{input}"


def quote(name: str) -> str:
    """Backtick-quote a possibly dotted name part by part."""
    return ".".join("`" + part.replace("`", "``") + "`" for part in name.split("."))


def literal(value: object) -> str:
    """Render a Python value as a SQL literal (strings, booleans, numbers, dates and timestamps)."""
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int | float):
        return str(value)
    iso = getattr(value, "isoformat", None)
    text = str(iso() if callable(iso) else value)
    return "'" + text.replace("\\", "\\\\").replace("'", "\\'") + "'"


def equal(column: str, value: object) -> str:
    """Return ``column = value`` or ``column IS NULL``."""
    return f"{quote(column)} IS NULL" if value is None else f"{quote(column)} = {literal(value)}"


def partition_predicate(values: Sequence[Mapping[str, object]]) -> str:
    """Return an ``OR`` of ``AND`` equalities, one group per partition, in a stable order."""
    groups = sorted("(" + " AND ".join(equal(c, v) for c, v in sorted(row.items())) + ")" for row in values)
    return " OR ".join(groups)


def column_list(columns: Sequence[str], prefix: str = "") -> str:
    """Return ``prefix`col``, ... for ``columns``."""
    return ", ".join(f"{prefix}{quote(c)}" for c in columns)


def key_match(keys: Sequence[str], left: str, right: str) -> str:
    """Return the equality of every key between two aliases."""
    return " AND ".join(f"{left}.{quote(k)} = {right}.{quote(k)}" for k in keys)


def _scalar(value: str) -> str:
    """Render text as a double-quoted YAML scalar (JSON strings are valid YAML)."""
    return json.dumps(value, ensure_ascii=False)


def metric_view_body(spec: MetricViewSpec) -> str:
    """Render the YAML body of a metric view from its typed fields, in declaration order."""
    lines = [f"version: {METRIC_VIEW_VERSION}", f"source: {_scalar(spec.source)}"]
    if spec.filter:
        lines.append(f"filter: {_scalar(spec.filter)}")
    if spec.joins:
        lines.append("joins:")
        for join in spec.joins:
            lines += [
                f"  - name: {_scalar(join.name)}",
                f"    source: {_scalar(join.source)}",
                f"    on: {_scalar(join.on)}",
            ]
    for section, fields in (("dimensions", spec.dimensions), ("measures", spec.measures)):
        if fields:
            lines.append(f"{section}:")
            for item in fields:
                lines += [f"  - name: {_scalar(item.name)}", f"    expr: {_scalar(item.expr)}"]
                if item.comment:
                    lines.append(f"    comment: {_scalar(item.comment)}")
    return "\n".join(lines) + "\n"


def cluster_clause(columns: Sequence[str], *, auto: bool = False) -> str:
    """Return ``CLUSTER BY AUTO``, ``CLUSTER BY (...)`` or ``CLUSTER BY NONE`` for no columns."""
    if auto:
        return "CLUSTER BY AUTO"
    return f"CLUSTER BY ({column_list(columns)})" if columns else "CLUSTER BY NONE"


def layout_clause(spec: WriteSpec) -> str:
    """Return the physical layout of a new table: `` PARTITIONED BY (...)``, a cluster clause or nothing."""
    if spec.partition_by:
        return f" PARTITIONED BY ({column_list(spec.partition_by)})"
    if spec.cluster_by or spec.cluster_auto:
        return " " + cluster_clause(spec.cluster_by, auto=spec.cluster_auto)
    return ""


def _column_ddl(column: Column, *, key: bool = False) -> str:
    required = key or not column.nullable
    ddl = f"{quote(column.name)} {column.type}{' NOT NULL' if required else ''}"
    return ddl + (f" COMMENT {literal(column.comment)}" if column.comment else "")


def foreign_key_clause(key: ForeignKey) -> str:
    """Return ``CONSTRAINT name FOREIGN KEY (...) REFERENCES table (...)``; no ref columns means its primary key."""
    referenced = f" ({column_list(key.ref_columns)})" if key.ref_columns else ""
    return (
        f"CONSTRAINT {quote(key.name)} FOREIGN KEY ({column_list(key.columns)}) "
        f"REFERENCES {quote(key.references)}{referenced}"
    )


def create_table_sql(target: str, definition: TableDefinition, spec: WriteSpec) -> tuple[str, ...]:
    """Return the statements that make ``target`` from its full declaration, in order.

    One ``CREATE TABLE`` with the columns and their comments (primary key columns ``NOT NULL``, as
    Unity Catalog requires), the primary key and foreign key constraints, the layout, the table comment and the
    properties; then one ``ALTER TABLE ... ADD CONSTRAINT ... CHECK`` per check, the way Delta adds them.
    """
    key = set(definition.primary_key)
    parts = [_column_ddl(column, key=column.name in key) for column in definition.columns]
    if definition.primary_key:
        name = f"pk_{target.rpartition('.')[2]}"
        parts.append(f"CONSTRAINT {quote(name)} PRIMARY KEY ({column_list(definition.primary_key)})")
    parts.extend(foreign_key_clause(key) for key in definition.foreign_keys)
    sql = f"CREATE TABLE {quote(target)} ({', '.join(parts)}){layout_clause(spec)}"
    if definition.comment:
        sql += f" COMMENT {literal(definition.comment)}"
    if definition.properties:
        pairs = ", ".join(f"{literal(key)} = {literal(value)}" for key, value in definition.properties)
        sql += f" TBLPROPERTIES ({pairs})"
    checks = (
        f"ALTER TABLE {quote(target)} ADD CONSTRAINT {quote(name)} CHECK ({expression})"
        for name, expression in definition.checks
    )
    return (sql, *checks)
