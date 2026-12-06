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

import dataclasses
import datetime as dt
import functools
import hashlib
import json
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from bricksmith.errors import PlanError, ValidationError
from bricksmith.evolution.diff import renamed_live
from bricksmith.evolution.errors import SchemaSpecError
from bricksmith.evolution.model import references, substitute
from bricksmith.evolution.planner import COLUMN_MAPPING, fingerprint
from bricksmith.evolution.relocate import running_dependents, table_exists, table_stats
from bricksmith.evolution.types import Array, Map, Struct
from bricksmith.storage.spec import ForeignKey
from bricksmith.storage.sql import foreign_key_clause, literal, quote

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from bricksmith.evolution.model import TableSchema
    from bricksmith.evolution.relocate import RelocationMap, RunningJob

    Reader = Callable[[str], TableSchema]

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
    rehearsal_schema: str = ""
    running: tuple[RunningJob, ...] = ()
    jobs_checked: bool = True

    @property
    def operations(self) -> tuple[RenameOp, ...]:
        """Every statement in execution order."""
        return (*self.fk_drops, *(o for t in self.tables for o in t.operations), *self.fk_adds)

    @property
    def refusals(self) -> tuple[str, ...]:
        """Why the plan cannot run; empty when it may."""
        found = [f"{t.table}: {t.reason}" for t in self.tables if t.state == REFUSED]
        return (*found, *self.job_refusals)

    @property
    def job_refusals(self) -> tuple[str, ...]:
        """The running-job part of :attr:`refusals`, the only part that also stops a resumed apply."""
        found = [f"job {j.name} (run {j.run_id}) is running and references {', '.join(j.matched)}"
                 for j in self.running]  # fmt: skip
        if not self.jobs_checked:
            found.append("running jobs could not be checked (no workspace client)")
        return tuple(found)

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
            "running": [j.to_dict() for j in self.running],
            "jobs_checked": self.jobs_checked,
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
            text = f"drop foreign key {name} referencing {key.references} (a renamed column)"
            drops.append(_op(FK_DROP, table, text, f"DROP CONSTRAINT {quote(name)}"))
            text = f"add foreign key {name} ({', '.join(moved.columns)}) referencing {moved.references}"
            adds.append(_op(FK_ADD, table, text, f"ADD {foreign_key_clause(moved)}"))
    return ColumnRenamePlan(tuple(tables), tuple(drops), tuple(adds), rename_map.digest(), rename_map.rehearsal_schema)


# --- journal ---------------------------------------------------------------------------------------------------------


def default_journal(map_path: Path | str) -> Path:
    """Return the journal path beside the map: ``<map stem>.journal.json``."""
    path = Path(map_path)
    return path.with_name(f"{path.stem}.journal.json")


@dataclass
class RenameJournal:
    """Per-table rehearsal results, restore versions and verification, plus the statement program of an apply."""

    path: Path | None = None
    data: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def read(cls, path: Path | str | None) -> RenameJournal:
        """Read the journal at ``path``; an absent file (or no path) is an empty journal."""
        if path is None:
            return cls()
        file = Path(path)
        if not file.exists():
            return cls(file)
        try:
            data = json.loads(file.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            msg = f"cannot read journal {file.name}: {error}"
            raise ColumnRenameSpecError(msg) from error
        return cls(file, data if isinstance(data, dict) else {})

    def table(self, name: str) -> dict[str, Any]:
        """Return the (mutable) entry of table ``name``."""
        return self.data.setdefault("tables", {}).setdefault(name.lower(), {"table": name})

    def program(self) -> dict[str, Any] | None:
        """Return the apply in progress (a statement not run or a table not verified), or ``None``."""
        found = self.data.get("program")
        if not isinstance(found, dict):
            return None
        ran = found.get("done", 0) >= len(found.get("operations", ()))
        verified = all(self.table(t).get("verified") for t in found.get("expected", {}))
        return None if ran and verified else found

    def write(self) -> None:
        """Write the journal, when it has a path."""
        if self.path is not None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(self.data, indent=2, sort_keys=True) + "\n", "utf-8")


# --- rehearsal and apply ---------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Rehearsal:
    """One table's rehearsal on a clone: whether it passed, and the foreign-key steps a clone cannot prove."""

    table: str
    clone: str
    passed: bool
    reason: str = ""
    not_rehearsed: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, object]:
        """Return the serializable form."""
        return {
            "table": self.table,
            "clone": self.clone,
            "passed": self.passed,
            "reason": self.reason,
            "not_rehearsed": list(self.not_rehearsed),
        }


def _has(schema: TableSchema, path: str) -> bool:
    """Whether ``path`` exists, through structs and the ``element``/``value`` of arrays and maps (case-insensitive)."""
    parts, scope, index = path.split("."), schema.columns, 0
    while True:
        found = next((f for f in scope if f.name.lower() == parts[index].lower()), None)
        if found is None:
            return False
        index += 1
        if index == len(parts):
            return True
        dtype = found.type
        while index < len(parts) and isinstance(dtype, Array | Map) and parts[index] in {"element", "value"}:
            dtype = dtype.element if isinstance(dtype, Array) else dtype.value
            index += 1
        if index == len(parts) or not isinstance(dtype, Struct):
            return False
        scope = dtype.fields


def _count(spark: Any, name: str) -> int:  # noqa: ANN401 - Spark session
    return int(spark.sql(f"SELECT COUNT(*) FROM {quote(name)}").collect()[0][0])


def _verify(spark: Any, name: str, expected: Mapping[str, str], rows: int | None, read: Reader) -> None:  # noqa: ANN401
    schema = read(name)
    missing = sorted(new for new in expected.values() if not _has(schema, new))
    left = sorted(old for old in expected if _has(schema, old))
    if missing or left:
        msg = f"{name}: missing {', '.join(missing) or '-'}; still present {', '.join(left) or '-'}"
        raise ColumnRenameVerificationError(msg)
    if rows is not None and (found := _count(spark, name)) != rows:
        msg = f"{name}: {found} rows after the renames, {rows} before"
        raise ColumnRenameVerificationError(msg)


def clone_name(rehearsal_schema: str, index: int, table: str) -> str:
    """Return the rehearsal clone name of the ``index``-th pending table."""
    return f"{rehearsal_schema}._bs_rename_rehearsal_{index}_{table.rpartition('.')[2]}"


def _foreign_key_steps(plan: ColumnRenamePlan, table: str) -> tuple[str, ...]:
    pattern = re.compile(rf"referencing {re.escape(table)}(?![\w.])", re.IGNORECASE)
    return tuple(
        f"{o.table}: {o.description}"
        for o in (*plan.fk_drops, *plan.fk_adds)
        if o.table.lower() == table.lower() or pattern.search(o.description)
    )


def _rehearse_one(spark: Any, plan: TablePlan, clone: str, read: Reader) -> None:  # noqa: ANN401 - Spark session
    spark.sql(f"CREATE TABLE {quote(clone)} SHALLOW CLONE {quote(plan.table)}")
    rows = _count(spark, clone)
    sub = plan_column_renames(ColumnRenameMap({clone: dict(plan.renames)}, ""), {clone: read(clone)}).tables[0]
    if sub.state == REFUSED:
        msg = f"{clone}: {sub.reason}"
        raise ColumnRenameVerificationError(msg)
    for op in sub.operations:
        spark.sql(op.sql)
    _verify(spark, clone, sub.expected, rows, read)


def rehearse(
    spark: Any,  # noqa: ANN401 - Spark session
    plan: ColumnRenamePlan,
    journal: RenameJournal,
    *,
    read: Reader | None = None,
    today: str | None = None,
) -> tuple[Rehearsal, ...]:
    """Rehearse every pending table on a shallow clone in ``rehearsal_schema`` and record each result.

    The clone gets the same renames (its own constraints included) and must end with the new paths, without the
    old ones and with the same row count; it is dropped afterwards, pass or fail. Foreign-key steps are listed as
    not rehearsed: a clone cannot prove a constraint that points at another table.
    """
    if plan.refusals:
        msg = "rehearsal refused, nothing was cloned: " + "; ".join(plan.refusals)
        raise ColumnRenameBlockedError(msg)
    reader = _reader(spark, read)
    stamp = today or _today()
    results: list[Rehearsal] = []
    for index, table in enumerate(plan.pending, 1):
        clone = clone_name(plan.rehearsal_schema, index, table.table)
        spark.sql(f"DROP TABLE IF EXISTS {quote(clone)}")
        try:
            _rehearse_one(spark, table, clone, reader)
            passed, reason = True, ""
        except Exception as error:  # noqa: BLE001 - any failure on the clone fails the rehearsal
            passed, reason = False, str(error)
        finally:
            spark.sql(f"DROP TABLE IF EXISTS {quote(clone)}")
        skipped = _foreign_key_steps(plan, table.table)
        result = Rehearsal(table.table, clone, passed, reason, skipped)
        journal.table(table.table)["rehearsal"] = {
            "passed": passed,
            "fingerprint": table.fingerprint,
            "date": stamp,
            "reason": reason,
            "not_rehearsed": list(skipped),
        }
        journal.write()
        results.append(result)
    return tuple(results)


def apply_refusals(plan: ColumnRenamePlan, journal: RenameJournal) -> tuple[str, ...]:
    """Why a fresh apply would refuse: plan refusals and each pending table without a current passing rehearsal."""
    found = list(plan.refusals)
    for table in plan.pending:
        rehearsal = journal.table(table.table).get("rehearsal")
        if not rehearsal:
            found.append(f"{table.table}: no rehearsal; run it with --rehearse first")
        elif not rehearsal.get("passed"):
            found.append(f"{table.table}: the rehearsal failed ({rehearsal.get('reason', '')}); fix and rehearse again")
        elif rehearsal.get("fingerprint") != table.fingerprint:
            found.append(f"{table.table}: the table changed since its rehearsal; rehearse again")
    return tuple(found)


def _start(spark: Any, plan: ColumnRenamePlan, journal: RenameJournal) -> dict[str, Any]:  # noqa: ANN401
    touched = {o.table.lower(): o.table for o in plan.operations}
    expected = {t.table.lower(): t.expected for t in plan.pending}
    for table in touched.values():
        rows, version = table_stats(spark, table)
        entry = journal.table(table)
        entry.update(rows=rows, restore_version=version)
        if table.lower() in expected:
            entry.update(step="started", verified=False)
        entry["restore"] = None if version is None else f"RESTORE TABLE {quote(table)} TO VERSION AS OF {version}"
    program = {
        "digest": plan.digest,
        "operations": [o.to_dict() for o in plan.operations],
        "expected": expected,
        "done": 0,
    }
    journal.data["program"] = program
    journal.write()
    return program


def _program(spark: Any, plan: ColumnRenamePlan, journal: RenameJournal) -> dict[str, Any] | None:  # noqa: ANN401
    """Return the program to run: the unfinished one in the journal, or a new one after the gate; ``None`` if empty."""
    program = journal.program()
    if program is not None and program.get("digest") != plan.digest:
        msg = "the journal holds an unfinished apply of another rename map; finish it or use another --journal"
        raise ColumnRenameBlockedError(msg)
    refusals = plan.job_refusals if program is not None else apply_refusals(plan, journal)
    if refusals:
        msg = "apply refused, nothing was changed: " + "; ".join(refusals)
        raise ColumnRenameBlockedError(msg)
    if program is None and not plan.empty:
        program = _start(spark, plan, journal)
    return program


def apply_column_renames(
    spark: Any,  # noqa: ANN401 - Spark session
    plan: ColumnRenamePlan,
    journal: RenameJournal,
    *,
    read: Reader | None = None,
    reporter: Callable[[str], None] | None = None,
) -> tuple[str, ...]:
    """Run the plan, or resume the apply the journal holds; return the descriptions of the statements that ran.

    A fresh apply refuses before any change unless :func:`apply_refusals` is empty. It then records each touched
    table's row count and restore version, stores the statement program, and runs it one statement at a time,
    verifying every table after its last statement. A failure leaves the journal at the failed statement, and the
    same command resumes there (only the running-job check runs again).
    """
    program = _program(spark, plan, journal)
    if program is None:
        return ()
    reader = _reader(spark, read)
    ops = [RenameOp.from_dict(o) for o in program["operations"]]
    last = {o.table.lower(): i for i, o in enumerate(ops) if o.phase == TABLE}

    def verify(table: str) -> None:
        entry = journal.table(table)
        if entry.get("verified"):
            return
        _verify(spark, table, program["expected"].get(table.lower(), {}), entry.get("rows"), reader)
        entry.update(step="verified", verified=True)
        journal.write()

    for table, index in last.items():
        if index < program["done"]:
            verify(journal.table(table)["table"])
    ran: list[str] = []
    for index in range(int(program["done"]), len(ops)):
        op = ops[index]
        if reporter is not None:
            reporter(f"{op.table}: {op.description}")
        spark.sql(op.sql)
        program["done"] = index + 1
        journal.write()
        ran.append(f"{op.table}: {op.description}")
        if last.get(op.table.lower()) == index:
            verify(op.table)
    return tuple(ran)


# --- Spark adapter ---------------------------------------------------------------------------------------------------


def _today() -> str:
    return dt.datetime.now(tz=dt.UTC).date().isoformat()


def _reader(spark: Any, read: Reader | None) -> Reader:  # noqa: ANN401 - Spark session
    if read is not None:
        return read
    from bricksmith.evolution.apply import read_live  # noqa: PLC0415 - Spark only when reading live tables

    return functools.partial(read_live, spark)


def plan_live(
    spark: Any,  # noqa: ANN401 - Spark session
    rename_map: ColumnRenameMap,
    *,
    workspace: Any = None,  # noqa: ANN401 - WorkspaceClient or a fake
    read: Reader | None = None,
) -> ColumnRenamePlan:
    """Plan against the live catalog: each table's schema and the running dependents (read-only)."""
    reader = _reader(spark, read)
    live = {t: reader(t) if table_exists(spark, t) else None for t in rename_map.tables}
    plan = plan_column_renames(rename_map, live)
    if workspace is None:
        return dataclasses.replace(plan, jobs_checked=False)
    running = running_dependents(workspace, cast("RelocationMap", rename_map))
    return dataclasses.replace(plan, running=running)
