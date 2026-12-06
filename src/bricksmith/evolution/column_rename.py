"""Rename columns across several Delta tables from one map: an ordered plan per table, a clone rehearsal, a gated apply.

A *rename map* (TOML or JSON) holds ``[tables."catalog.schema.table"]`` tables of ``old path = new leaf name``; a
dotted path renames a nested struct field, as ``EvolutionPolicy.renames`` does. ``rehearsal_schema`` names the
``catalog.schema`` where the rehearsal clones go, and ``watch_jobs`` lists jobs that block apply while they run. A
table listed with no renames is a consumer: its foreign keys to a renamed key are dropped and re-added.

:func:`plan_column_renames` is Spark-free: it takes each table's live schema and orders, per table, the column-mapping
upgrade, the constraint drops, the renames (nested fields first) and the constraint re-adds, with foreign keys
dropped before every table and re-added after them all.
"""

from __future__ import annotations

import hashlib
import json
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from bricksmith.errors import PlanError, ValidationError
from bricksmith.evolution.diff import renamed_live
from bricksmith.evolution.errors import SchemaSpecError
from bricksmith.evolution.model import references, substitute
from bricksmith.evolution.planner import COLUMN_MAPPING, fingerprint
from bricksmith.storage.spec import ForeignKey
from bricksmith.storage.sql import foreign_key_clause, literal, quote

if TYPE_CHECKING:
    from collections.abc import Mapping

    from bricksmith.evolution.model import TableSchema

_PART = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_\-]*$")
_LEAF = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

PENDING = "pending"
DONE = "done"
REFUSED = "refused"

FK_DROP = "fk_drop"
TABLE = "table"
FK_ADD = "fk_add"


class ColumnRenameSpecError(ValidationError):
    """A rename map is malformed: bad names, colliding renames or a rehearsal schema inside the map."""

    code = "column_rename_spec_error"


class ColumnRenameBlockedError(PlanError):
    """Apply cannot run: a table is refused or stale, the rehearsal is missing, or a dependent job runs."""

    code = "column_rename_blocked"


class ColumnRenameVerificationError(PlanError):
    """A table was renamed but its columns or row count do not match; the journal keeps the progress."""

    code = "column_rename_verification_failed"


def _three_part(name: str, what: str) -> str:
    parts = name.split(".")
    if len(parts) != 3 or not all(_PART.match(p) for p in parts):  # noqa: PLR2004 - catalog.schema.table
        msg = f"{what} {name!r} is not a three-part name (catalog.schema.table)"
        raise ColumnRenameSpecError(msg)
    return name


def new_path(old: str, new: str) -> str:
    """Return the full path a rename of ``old`` to leaf ``new`` produces."""
    parent = old.rpartition(".")[0]
    return f"{parent}.{new}" if parent else new


def final_paths(renames: Mapping[str, str]) -> dict[str, str]:
    """Old path to its path after every rename, a renamed parent included."""
    out: dict[str, str] = {}
    for old in renames:
        parts = old.split(".")
        out[old] = ".".join(renames.get(".".join(parts[: i + 1]), part) for i, part in enumerate(parts))
    return out


@dataclass(frozen=True)
class ColumnRenameMap:
    """A parsed rename map: table to ``{old path: new leaf}``, the rehearsal schema and the watched jobs."""

    tables: Mapping[str, Mapping[str, str]]
    rehearsal_schema: str
    watch_jobs: tuple[str, ...] = ()

    @property
    def names(self) -> tuple[str, ...]:
        """Every mapped table name, in map order (the running-job check matches these)."""
        return tuple(self.tables)

    def digest(self) -> str:
        """Return a short stable hash of the renames, so a journal is never resumed under another map."""
        text = json.dumps({t: dict(sorted(r.items())) for t, r in self.tables.items()}, sort_keys=True)
        return hashlib.sha256(text.encode()).hexdigest()[:16]


def _renames(table: str, raw: object) -> dict[str, str]:
    if not isinstance(raw, dict):
        msg = f"tables.{table} must be a table of old path = new name"
        raise ColumnRenameSpecError(msg)
    out: dict[str, str] = {}
    for old, new in raw.items():
        if not isinstance(new, str) or not _LEAF.match(new):
            msg = f"{table}: the new name of {old!r} must be one identifier (a leaf name, no dots)"
            raise ColumnRenameSpecError(msg)
        if not all(_LEAF.match(p) for p in str(old).split(".")):
            msg = f"{table}: {old!r} is not a column path"
            raise ColumnRenameSpecError(msg)
        if old.rpartition(".")[2].lower() == new.lower():
            msg = f"{table}: {old} is renamed to itself"
            raise ColumnRenameSpecError(msg)
        out[str(old)] = new
    targets = [new_path(o, n).lower() for o, n in out.items()]
    collided = sorted({t for t in targets if targets.count(t) > 1})
    if collided:
        msg = f"{table}: several renames share a target: {', '.join(collided)}"
        raise ColumnRenameSpecError(msg)
    return out


def parse_column_rename_map(data: Mapping[str, Any]) -> ColumnRenameMap:
    """Validate a rename-map mapping: ``tables``, ``rehearsal_schema`` and optional ``watch_jobs``."""
    unknown = set(data) - {"tables", "rehearsal_schema", "watch_jobs"}
    if unknown:
        msg = f"unknown rename map keys: {', '.join(sorted(unknown))}"
        raise ColumnRenameSpecError(msg)
    raw = data.get("tables")
    if not isinstance(raw, dict) or not raw:
        msg = "a rename map needs a non-empty 'tables' table"
        raise ColumnRenameSpecError(msg)
    tables = {_three_part(t, "table"): _renames(t, r) for t, r in raw.items()}
    if not any(tables.values()):
        msg = "a rename map needs at least one rename"
        raise ColumnRenameSpecError(msg)
    lowered = [t.lower() for t in tables]
    if len(set(lowered)) != len(lowered):
        msg = "a table is listed twice (names are case-insensitive)"
        raise ColumnRenameSpecError(msg)
    schema = data.get("rehearsal_schema")
    parts = schema.split(".") if isinstance(schema, str) else []
    if len(parts) != 2 or not all(_PART.match(p) for p in parts):  # noqa: PLR2004 - catalog.schema
        msg = "'rehearsal_schema' must be a two-part name (catalog.schema) where the rehearsal clones go"
        raise ColumnRenameSpecError(msg)
    inside = sorted(t for t in tables if t.lower().rpartition(".")[0] == str(schema).lower())
    if inside:
        msg = f"the rehearsal schema holds a mapped table ({', '.join(inside)}); use a scratch schema"
        raise ColumnRenameSpecError(msg)
    watch = data.get("watch_jobs", [])
    if not isinstance(watch, list) or not all(isinstance(w, str) for w in watch):
        msg = "'watch_jobs' must be a list of job names"
        raise ColumnRenameSpecError(msg)
    return ColumnRenameMap(tables, str(schema), tuple(watch))


def load_column_rename_map(path: Path | str) -> ColumnRenameMap:
    """Load a ``.toml`` or ``.json`` rename map."""
    file = Path(path)
    try:
        text = file.read_text(encoding="utf-8")
        data = tomllib.loads(text) if file.suffix == ".toml" else json.loads(text)
    except (OSError, ValueError) as error:
        msg = f"cannot read {file.name}: {error}"
        raise ColumnRenameSpecError(msg) from error
    if not isinstance(data, dict):
        msg = f"{file.name} must hold a table or an object"
        raise ColumnRenameSpecError(msg)
    return parse_column_rename_map(data)


# --- planning --------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class RenameOp:
    """One statement of the plan: its phase, its table, what it does and its SQL."""

    phase: str
    table: str
    description: str
    sql: str

    def to_dict(self) -> dict[str, str]:
        """Return the serializable form."""
        return {"phase": self.phase, "table": self.table, "description": self.description, "sql": self.sql}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> RenameOp:
        """Rebuild an operation from :meth:`to_dict` output."""
        return cls(str(data["phase"]), str(data["table"]), str(data["description"]), str(data["sql"]))


@dataclass(frozen=True)
class TablePlan:
    """One table: the renames still to do, those already done, its ordered statements and its live fingerprint."""

    table: str
    state: str
    fingerprint: str = ""
    renames: Mapping[str, str] = field(default_factory=dict)
    applied: tuple[str, ...] = ()
    operations: tuple[RenameOp, ...] = ()
    reason: str = ""

    @property
    def expected(self) -> dict[str, str]:
        """Old path to the path each pending rename ends at, a renamed parent included."""
        return final_paths(self.renames)

    def to_dict(self) -> dict[str, object]:
        """Return the serializable form."""
        return {
            "table": self.table,
            "state": self.state,
            "fingerprint": self.fingerprint,
            "renames": dict(self.renames),
            "applied": list(self.applied),
            "operations": [o.to_dict() for o in self.operations],
            "reason": self.reason,
        }


@dataclass(frozen=True)
class ColumnRenamePlan:
    """Foreign-key drops, each table's statements, and foreign-key re-adds, in execution order."""

    tables: tuple[TablePlan, ...]
    fk_drops: tuple[RenameOp, ...] = ()
    fk_adds: tuple[RenameOp, ...] = ()
    digest: str = ""

    @property
    def operations(self) -> tuple[RenameOp, ...]:
        """Every statement in execution order."""
        return (*self.fk_drops, *(o for t in self.tables for o in t.operations), *self.fk_adds)

    @property
    def refusals(self) -> tuple[str, ...]:
        """Why the plan cannot run; empty when it may."""
        return tuple(f"{t.table}: {t.reason}" for t in self.tables if t.state == REFUSED)

    @property
    def pending(self) -> tuple[TablePlan, ...]:
        """The tables that still have renames to do."""
        return tuple(t for t in self.tables if t.state == PENDING)

    @property
    def empty(self) -> bool:
        """Whether nothing is left to do."""
        return not self.operations

    def to_dict(self) -> dict[str, object]:
        """Return the serializable form."""
        return {
            "ok": not self.refusals,
            "tables": [t.to_dict() for t in self.tables],
            "fk_drops": [o.to_dict() for o in self.fk_drops],
            "fk_adds": [o.to_dict() for o in self.fk_adds],
            "refusals": list(self.refusals),
        }

    def to_text(self) -> str:
        """Return a numbered, readable listing."""
        lines: list[str] = []
        for table in self.tables:
            done = f"  (already renamed: {', '.join(table.applied)})" if table.applied else ""
            lines.append(f"{table.table}: [{table.state}]{done}" + (f"  {table.reason}" if table.reason else ""))
        lines += [f"{n:>3}. {o.table}: {o.description}" for n, o in enumerate(self.operations, 1)]
        lines += [f"refused: {r}" for r in self.refusals]
        return "\n".join(lines)


def _op(phase: str, table: str, text: str, tail: str) -> RenameOp:
    return RenameOp(phase, table, text, f"ALTER TABLE {quote(table)} {tail}")


def _split_renames(live: TableSchema, renames: Mapping[str, str]) -> tuple[dict[str, str], list[str]]:
    """Return the pending renames and the old paths already renamed; raise on a missing source or taken target."""
    pending: dict[str, str] = {}
    applied: list[str] = []
    for old, new in renames.items():
        _, changes = renamed_live(live, {old: new})
        if changes:
            pending[old] = new
        else:
            applied.append(old)
    return pending, applied


def _renamed_key(key: ForeignKey, own: Mapping[str, str], referenced: Mapping[str, str]) -> ForeignKey:
    return ForeignKey(
        key.name,
        tuple(own.get(c, c) for c in key.columns),
        key.references,
        tuple(referenced.get(c, c) for c in key.ref_columns),
    )


def _table_ops(table: str, live: TableSchema, pending: Mapping[str, str]) -> list[RenameOp]:
    ops: list[RenameOp] = []
    if live.properties.get("delta.columnMapping.mode") != "name":
        pairs = ", ".join(f"{literal(k)} = {literal(v)}" for k, v in sorted(COLUMN_MAPPING.items()))
        text = "enable column mapping by name (an irreversible protocol upgrade)"
        ops.append(_op(TABLE, table, text, f"SET TBLPROPERTIES ({pairs})"))
    paths = final_paths(pending)
    top = {old: path for old, path in paths.items() if "." not in old}
    key = live.primary_key or ()
    rekey = bool(set(key) & set(top))
    if rekey:
        if not live.key_name:
            msg = "the primary key includes a renamed column but its constraint name is unknown"
            raise SchemaSpecError(msg)
        ops.append(_op(TABLE, table, f"drop primary key {live.key_name}", f"DROP CONSTRAINT {quote(live.key_name)}"))
    checks = sorted(n for n, e in live.checks.items() if any(references(e, p) for p in paths))
    why = "(references a renamed column)"
    ops.extend(_op(TABLE, table, f"drop check {n} {why}", f"DROP CONSTRAINT {quote(n)}") for n in checks)
    for old in sorted(pending, key=lambda p: (-p.count("."), p)):
        new = pending[old]
        text = f"rename column {old} to {new}"
        ops.append(_op(TABLE, table, text, f"RENAME COLUMN {quote(old)} TO {quote(new)}"))
    for name in checks:
        expression = live.checks[name]
        for old, path in sorted(paths.items(), key=lambda p: -p[0].count(".")):
            expression = substitute(expression, old, path)
        text = f"add check {name}: {expression}"
        ops.append(_op(TABLE, table, text, f"ADD CONSTRAINT {quote(name)} CHECK ({expression})"))
    if rekey:
        columns = [top.get(c, c) for c in key]
        cols = ", ".join(quote(c) for c in columns)
        text = f"add primary key {live.key_name} ({', '.join(columns)})"
        ops.append(_op(TABLE, table, text, f"ADD CONSTRAINT {quote(str(live.key_name))} PRIMARY KEY ({cols})"))
    return ops


def plan_column_renames(rename_map: ColumnRenameMap, live: Mapping[str, TableSchema | None]) -> ColumnRenamePlan:
    """Plan every mapped table from its live schema (``None`` when the table does not exist); reads nothing else.

    Per table: column mapping, primary-key and check drops, renames (deepest nested field first), check and key
    re-adds. Foreign keys of any mapped table whose columns or referenced columns are renamed are dropped before
    every table and re-added, with the new names, after them all.
    """
    found = {k.lower(): v for k, v in live.items()}
    top_renames: dict[str, dict[str, str]] = {}
    tables: list[TablePlan] = []
    for table, renames in rename_map.tables.items():
        schema = found.get(table.lower())
        if schema is None:
            tables.append(TablePlan(table, REFUSED, reason="the table does not exist"))
            continue
        try:
            pending, applied = _split_renames(schema, renames)
            ops = _table_ops(table, schema, pending) if pending else []
        except SchemaSpecError as error:
            tables.append(TablePlan(table, REFUSED, fingerprint(schema), reason=str(error)))
            continue
        top_renames[table.lower()] = {o: n for o, n in pending.items() if "." not in o}
        state = PENDING if pending else DONE
        tables.append(TablePlan(table, state, fingerprint(schema), pending, tuple(applied), tuple(ops)))
    drops: list[RenameOp] = []
    adds: list[RenameOp] = []
    for table in rename_map.tables:
        schema = found.get(table.lower())
        if schema is None:
            continue
        own = top_renames.get(table.lower(), {})
        for name, key in sorted(schema.foreign_keys.items()):
            referenced = top_renames.get(key.references.lower(), {})
            if not (set(key.columns) & set(own) or set(key.ref_columns) & set(referenced)):
                continue
            moved = _renamed_key(key, own, referenced)
            text = f"drop foreign key {name} (a renamed column)"
            drops.append(_op(FK_DROP, table, text, f"DROP CONSTRAINT {quote(name)}"))
            text = f"add foreign key {name} ({', '.join(moved.columns)}) referencing {moved.references}"
            adds.append(_op(FK_ADD, table, text, f"ADD {foreign_key_clause(moved)}"))
    return ColumnRenamePlan(tuple(tables), tuple(drops), tuple(adds), rename_map.digest())
