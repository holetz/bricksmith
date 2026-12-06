"""Parse and validate the write metadata a task declares (pure; no Spark)."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from bricksmith.storage.errors import WriteSpecError
from bricksmith.storage.sql import literal, quote

if TYPE_CHECKING:
    from collections.abc import Mapping

TABLE_STRATEGIES = ("overwrite", "static_refresh", "replace_partitions", "append", "merge", "scd2")
OBJECT_STRATEGIES = ("view", "materialized_view", "function", "metric_view")
STRATEGIES = (*TABLE_STRATEGIES, *OBJECT_STRATEGIES)
EMPTY_POLICIES = ("fail", "skip", "allow_empty")
LATE_POLICIES = ("fail", "drop", "accept")
_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


@dataclass(frozen=True)
class Window:
    """A half-open temporal window ``[start, end)`` over one column; bounds are ISO literals."""

    column: str
    start: str
    end: str

    def to_dict(self) -> dict[str, str]:
        """Return the serializable form."""
        return {"column": self.column, "end": self.end, "start": self.start}


@dataclass(frozen=True)
class Column:
    """One declared column of a table definition; ``type`` is the declared SQL type text."""

    name: str
    type: str
    nullable: bool = True
    comment: str = ""

    def to_dict(self) -> dict[str, object]:
        """Return the serializable form."""
        return {"comment": self.comment, "name": self.name, "nullable": self.nullable, "type": self.type}


@dataclass(frozen=True)
class ForeignKey:
    """One foreign key: its ``columns`` reference ``ref_columns`` of the table ``references``.

    ``references`` is a task output in a declaration and a physical table once planned; empty
    ``ref_columns`` stand for the referenced table's primary key.
    """

    name: str
    columns: tuple[str, ...]
    references: str
    ref_columns: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, object]:
        """Return the serializable form (the ``foreign_keys`` entry without its name)."""
        out: dict[str, object] = {"columns": list(self.columns), "references": self.references}
        if self.ref_columns:
            out["ref_columns"] = list(self.ref_columns)
        return out


_FOREIGN_KEY_KEYS = frozenset({"columns", "references", "ref_columns"})


def parse_foreign_keys(raw: object) -> tuple[ForeignKey, ...]:
    """Validate ``foreign_keys``: constraint name to ``{"columns", "references", "ref_columns"}``, sorted by name."""
    if raw is None:
        return ()
    if not isinstance(raw, dict):
        msg = "foreign_keys must map a constraint name to {columns, references, ref_columns}"
        raise _fail(msg)
    entries: dict[object, object] = raw
    keys: list[ForeignKey] = []
    for name, entry in sorted(entries.items(), key=lambda item: str(item[0])):
        label = f"foreign key {name!r}"
        _identifier(name, "foreign key name")
        if not isinstance(entry, dict) or not set(entry) <= _FOREIGN_KEY_KEYS or "columns" not in entry:
            msg = f"{label} must be a mapping with columns, references and an optional ref_columns"
            raise _fail(msg)
        body: dict[str, object] = entry
        columns = _columns(body, "columns")
        ref_columns = _columns(body, "ref_columns")
        if not columns:
            msg = f"{label} needs at least one column"
            raise _fail(msg)
        if ref_columns and len(ref_columns) != len(columns):
            msg = f"{label} lists {len(columns)} column(s) but {len(ref_columns)} ref_columns"
            raise _fail(msg)
        keys.append(ForeignKey(str(name), columns, _text(body.get("references"), f"{label} references"), ref_columns))
    return tuple(keys)


@dataclass(frozen=True)
class TableDefinition:
    """What a table is created with: columns, description, primary key, checks, properties and foreign keys."""

    columns: tuple[Column, ...]
    comment: str = ""
    primary_key: tuple[str, ...] = ()
    checks: tuple[tuple[str, str], ...] = ()
    properties: tuple[tuple[str, str], ...] = ()
    foreign_keys: tuple[ForeignKey, ...] = ()

    def to_dict(self) -> dict[str, object]:
        """Return the serializable form; ``foreign_keys`` appear only when declared."""
        out: dict[str, object] = {
            "checks": dict(self.checks),
            "columns": [c.to_dict() for c in self.columns],
            "comment": self.comment,
            "primary_key": list(self.primary_key),
            "properties": dict(self.properties),
        }
        if self.foreign_keys:
            out["foreign_keys"] = {key.name: key.to_dict() for key in self.foreign_keys}
        return out


@dataclass(frozen=True)
class MetricField:
    """One metric view dimension or measure: a name, its SQL expression and an optional comment."""

    name: str
    expr: str
    comment: str = ""

    def to_dict(self) -> dict[str, str]:
        """Return the serializable form."""
        return {"comment": self.comment, "expr": self.expr, "name": self.name}


@dataclass(frozen=True)
class MetricJoin:
    """One metric view join: the name it is referenced by, its source and the join condition."""

    name: str
    source: str
    on: str

    def to_dict(self) -> dict[str, str]:
        """Return the serializable form."""
        return {"name": self.name, "on": self.on, "source": self.source}


@dataclass(frozen=True)
class MetricViewSpec:
    """The typed body of a metric view."""

    source: str
    measures: tuple[MetricField, ...]
    dimensions: tuple[MetricField, ...] = ()
    filter: str = ""
    joins: tuple[MetricJoin, ...] = ()

    def to_dict(self) -> dict[str, object]:
        """Return the serializable form."""
        return {
            "dimensions": [d.to_dict() for d in self.dimensions],
            "filter": self.filter,
            "joins": [j.to_dict() for j in self.joins],
            "measures": [m.to_dict() for m in self.measures],
            "source": self.source,
        }


@dataclass(frozen=True)
class WriteSlice:
    """The execution slice a write is narrowed to: the owning column and its values (empty: every value)."""

    column: str
    values: tuple[str, ...] = ()
    dimension: str = ""
    selection: str = ""

    def predicate(self) -> str:
        """Return the SQL predicate of the slice's rows, or ``""`` for ``all``."""
        if not self.values:
            return ""
        return f"{quote(self.column)} IN ({', '.join(literal(v) for v in self.values)})"

    def to_dict(self) -> dict[str, object]:
        """Return the serializable form."""
        return {
            "column": self.column, "dimension": self.dimension, "selection": self.selection, "values": list(self.values)
        }  # fmt: skip


@dataclass(frozen=True)
class WriteSpec:
    """Validated write metadata of one task output."""

    strategy: str
    on_empty: str = "fail"
    keys: tuple[str, ...] = ()
    partition_by: tuple[str, ...] = ()
    cluster_by: tuple[str, ...] = ()
    cluster_auto: bool = False
    partitions: tuple[tuple[tuple[str, object], ...], ...] = ()
    window: Window | None = None
    late_input: str = "fail"
    update_columns: tuple[str, ...] = ()
    allow_duplicates: bool = False
    force: bool = False
    tracked: tuple[str, ...] = ()
    effective: str = ""
    valid_from: str = "valid_from"
    valid_to: str = "valid_to"
    current: str = "is_current"
    verify: bool = True
    enforce_primary_key: bool = True
    enforce_registry_constraints: bool = True
    input_checks: tuple[str, ...] = ()
    target_checks: tuple[str, ...] = ()
    params: str = ""
    returns: str = ""
    metric_view: MetricViewSpec | None = None
    definition: TableDefinition | None = None
    slice: WriteSlice | None = None
    extra: dict[str, object] = field(default_factory=dict)

    def to_dict(self) -> dict[str, object]:
        """Return the serializable form (stable, sorted by key when dumped)."""
        return {
            "allow_duplicates": self.allow_duplicates,
            "cluster_by": "auto" if self.cluster_auto else list(self.cluster_by),
            "current": self.current,
            "definition": self.definition.to_dict() if self.definition else None,
            "effective": self.effective,
            "enforce_primary_key": self.enforce_primary_key,
            "enforce_registry_constraints": self.enforce_registry_constraints,
            "force": self.force,
            "input_checks": list(self.input_checks),
            "keys": list(self.keys),
            "late_input": self.late_input,
            "metric_view": self.metric_view.to_dict() if self.metric_view else None,
            "on_empty": self.on_empty,
            "partition_by": list(self.partition_by),
            "partitions": [dict(p) for p in self.partitions],
            "returns": self.returns,
            "strategy": self.strategy,
            "target_checks": list(self.target_checks),
            "tracked": list(self.tracked),
            "update_columns": list(self.update_columns),
            "valid_from": self.valid_from,
            "valid_to": self.valid_to,
            "verify": self.verify,
            "window": self.window.to_dict() if self.window else None,
            **({"slice": self.slice.to_dict()} if self.slice is not None else {}),
        }


def _fail(message: str) -> WriteSpecError:
    return WriteSpecError(message)


def _identifier(value: object, what: str) -> str:
    if not isinstance(value, str) or not _IDENT.fullmatch(value):
        msg = f"{what} must be a plain column name, got {value!r}"
        raise _fail(msg)
    return value


def _columns(options: Mapping[str, object], name: str) -> tuple[str, ...]:
    value = options.get(name)
    if value is None:
        return ()
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list | tuple):
        msg = f"{name} must be a column name or a list of column names"
        raise _fail(msg)
    columns = tuple(_identifier(item, f"{name} entry") for item in value)
    if len(set(columns)) != len(columns):
        msg = f"{name} lists a column twice"
        raise _fail(msg)
    return columns


def _slice(options: Mapping[str, object]) -> WriteSlice | None:
    """Return the execution slice the runner attached to the write options, if any."""
    raw = options.get("slice")
    if raw is None:
        return None
    values = raw.get("values") if isinstance(raw, dict) else None  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
    if not isinstance(raw, dict) or not isinstance(values, list | tuple):
        msg = "slice must be a mapping with column and values"
        raise _fail(msg)
    listed = tuple(str(v) for v in values)  # pyright: ignore[reportUnknownVariableType, reportUnknownArgumentType]
    column = _identifier(raw.get("column"), "slice column")  # pyright: ignore[reportUnknownMemberType]
    return WriteSlice(column, listed, str(raw.get("dimension", "")), str(raw.get("selection", "")))  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]


def _texts(options: Mapping[str, object], name: str) -> tuple[str, ...]:
    value = options.get(name) or ()
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list | tuple) or not all(isinstance(v, str) and v.strip() for v in value):
        msg = f"{name} must be a list of non-empty SQL boolean expressions"
        raise _fail(msg)
    return tuple(value)


def _choice(options: Mapping[str, object], name: str, allowed: tuple[str, ...], default: str) -> str:
    value = options.get(name, default)
    if value not in allowed:
        msg = f"{name} must be one of {', '.join(allowed)}, got {value!r}"
        raise _fail(msg)
    return str(value)


def _window(options: Mapping[str, object]) -> Window | None:
    raw = options.get("window")
    if raw is None:
        return None
    if not isinstance(raw, dict) or set(raw) != {"column", "start", "end"}:
        msg = "window must be a mapping with exactly column, start and end"
        raise _fail(msg)
    start, end = raw["start"], raw["end"]
    if not (isinstance(start, str) and isinstance(end, str) and start and end and start < end):
        msg = "window start and end must be ISO strings with start before end"
        raise _fail(msg)
    return Window(_identifier(raw["column"], "window column"), start, end)


def _cluster_by(options: Mapping[str, object]) -> tuple[tuple[str, ...], bool]:
    """Return the liquid clustering columns and whether clustering is ``auto``."""
    if options.get("cluster_by") == "auto":
        return (), True
    return _columns(options, "cluster_by"), False


def _partitions(
    options: Mapping[str, object], partition_by: tuple[str, ...]
) -> tuple[tuple[tuple[str, object], ...], ...]:
    """Return the listed slice values: one shared column set that includes every ``partition_by`` column."""
    raw = options.get("partitions")
    if raw is None:
        return ()
    if not isinstance(raw, list) or not raw or not all(isinstance(item, dict) and item for item in raw):
        msg = "partitions must be a non-empty list of {column: value} mappings"
        raise _fail(msg)
    entries: list[dict[str, object]] = raw
    extra = sorted(_identifier(c, "partitions column") for c in entries[0] if c not in partition_by)
    columns = (*partition_by, *extra)
    parts: list[tuple[tuple[str, object], ...]] = []
    for item in entries:
        if set(item) != set(columns):
            what = "every partition_by column and the same columns" if partition_by else "the same columns"
            msg = f"each partitions entry must give {what}"
            raise _fail(msg)
        if not all(isinstance(v, str | int | bool) for v in item.values()):
            msg = "partition values must be strings, integers or booleans"
            raise _fail(msg)
        parts.append(tuple((c, item[c]) for c in columns))
    return tuple(sorted(set(parts), key=repr))


def _text(value: object, what: str) -> str:
    if not isinstance(value, str) or not value.strip():
        msg = f"{what} must be non-empty text, got {value!r}"
        raise _fail(msg)
    return value.strip()


def _metric_fields(raw: object, what: str) -> tuple[MetricField, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list) or not all(isinstance(item, dict) for item in raw):
        msg = f"{what} must be a list of {{name, expr, comment}} mappings"
        raise _fail(msg)
    entries: list[dict[str, object]] = raw
    fields: list[MetricField] = []
    for item in entries:
        if not set(item) <= {"name", "expr", "comment"}:
            msg = f"{what} entry {item!r} takes only name, expr and comment"
            raise _fail(msg)
        comment = item.get("comment", "")
        if not isinstance(comment, str):
            msg = f"{what} comment must be text, got {comment!r}"
            raise _fail(msg)
        fields.append(
            MetricField(_identifier(item.get("name"), f"{what} name"), _text(item.get("expr"), f"{what} expr"), comment)
        )
    return tuple(fields)


def _metric_joins(raw: object) -> tuple[MetricJoin, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list) or not all(
        isinstance(item, dict) and set(item) == {"name", "source", "on"} for item in raw
    ):
        msg = "joins must be a list of {name, source, on} mappings"
        raise _fail(msg)
    entries: list[dict[str, object]] = raw
    return tuple(
        MetricJoin(_identifier(j["name"], "join name"), _text(j["source"], "join source"), _text(j["on"], "join on"))
        for j in entries
    )


def _metric_view(options: Mapping[str, object]) -> MetricViewSpec:
    """Validate the typed metric view body: a source, at least one measure, unique field names."""
    spec = MetricViewSpec(
        source=_text(options.get("source"), "metric view source"),
        measures=_metric_fields(options.get("measures"), "measures"),
        dimensions=_metric_fields(options.get("dimensions"), "dimensions"),
        filter=_text(options["filter"], "metric view filter") if "filter" in options else "",
        joins=_metric_joins(options.get("joins")),
    )
    if not spec.measures:
        msg = "a metric view needs at least one measure"
        raise _fail(msg)
    names = [f.name for f in (*spec.dimensions, *spec.measures)] + [j.name for j in spec.joins]
    if len(set(names)) != len(names):
        msg = f"metric view dimension, measure and join names must be unique: {names}"
        raise _fail(msg)
    return spec


def _pairs(options: Mapping[str, object], name: str) -> tuple[tuple[str, str], ...]:
    raw = options.get(name) or {}
    if not isinstance(raw, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in raw.items()):
        msg = f"{name} must be a mapping of text to text"
        raise _fail(msg)
    entries: dict[str, str] = raw
    return tuple(sorted(entries.items()))


def _definition(options: Mapping[str, object]) -> TableDefinition | None:
    """Return the declared table definition, or ``None`` when the options carry no ``schema``."""
    raw = options.get("schema")
    if raw is None:
        return None
    if not isinstance(raw, list) or not raw or not all(isinstance(c, dict) for c in raw):
        msg = "schema must be a non-empty list of {name, type, nullable, comment} columns"
        raise _fail(msg)
    entries: list[dict[str, object]] = raw
    columns = tuple(
        Column(
            _identifier(c.get("name"), "schema column"),
            "" if c.get("registry") is not None and not c.get("type") else _text(c.get("type"), "schema column type"),
            c.get("nullable", True) is not False,
            str(c.get("comment", "")),
        )
        for c in entries
    )
    comment = options.get("comment", "")
    if not isinstance(comment, str):
        msg = "comment must be text"
        raise _fail(msg)
    foreign_keys = parse_foreign_keys(options.get("foreign_keys"))
    names = {c.name for c in columns}
    for key in foreign_keys:
        unknown = sorted(set(key.columns) - names)
        if unknown:
            msg = f"foreign key {key.name!r} names columns that are not in schema: {unknown}"
            raise _fail(msg)
    return TableDefinition(
        columns,
        comment,
        _columns(options, "primary_key"),
        _pairs(options, "checks"),
        _pairs(options, "properties"),
        foreign_keys,
    )


def resolve_strategy(options: Mapping[str, object], operation: str | None) -> str:
    """Return the strategy: the operation when it names one, else ``metadata.write`` for the generic ``write``."""
    declared = options.get("write")
    if operation in STRATEGIES:
        return str(operation)
    if operation in (None, "write") and isinstance(declared, str) and declared in STRATEGIES:
        return declared
    msg = (
        f"no write strategy for operation {operation!r}"
        f" (metadata write={declared!r}); use one of {', '.join(STRATEGIES)}"
    )
    raise _fail(msg)


def parse_write_spec(options: Mapping[str, object], operation: str | None = None) -> WriteSpec:  # noqa: C901 - one rule per strategy
    """Validate ``options`` (a task's write metadata) for the strategy ``operation`` selects."""
    strategy = resolve_strategy(options, operation)
    keys = _columns(options, "keys")
    partition_by = _columns(options, "partition_by")
    cluster_by, cluster_auto = _cluster_by(options)
    if partition_by and (cluster_by or cluster_auto):
        msg = "a table is laid out by partition_by or cluster_by, not both"
        raise _fail(msg)
    window = _window(options)
    partitions = _partitions(options, partition_by)
    tracked = _columns(options, "tracked")
    late = _choice(options, "late_input", LATE_POLICIES, "fail")
    spec = WriteSpec(
        strategy=strategy,
        on_empty=_choice(options, "on_empty", EMPTY_POLICIES, "fail"),
        keys=keys,
        partition_by=partition_by,
        cluster_by=cluster_by,
        cluster_auto=cluster_auto,
        partitions=partitions,
        window=window,
        late_input=late,
        update_columns=_columns(options, "update_columns"),
        allow_duplicates=options.get("allow_duplicates") is True,
        force=options.get("force") is True,
        tracked=tracked,
        effective=_identifier(options["effective"], "effective") if "effective" in options else "",
        valid_from=_identifier(options.get("valid_from", "valid_from"), "valid_from"),
        valid_to=_identifier(options.get("valid_to", "valid_to"), "valid_to"),
        current=_identifier(options.get("current", "is_current"), "current"),
        verify=options.get("verify", True) is not False,
        enforce_primary_key=options.get("enforce_primary_key", True) is not False,
        enforce_registry_constraints=options.get("enforce_registry_constraints", True) is not False,
        input_checks=_texts(options, "input_checks"),
        target_checks=_texts(options, "target_checks"),
        params=str(options.get("params", "")),
        returns=str(options.get("returns", "")),
        metric_view=_metric_view(options) if strategy == "metric_view" else None,
        definition=_definition(options) if strategy in TABLE_STRATEGIES else None,
        slice=_slice(options) if strategy in TABLE_STRATEGIES else None,
    )
    if strategy == "replace_partitions":
        if not partition_by and window is None and not partitions:
            msg = "replace_partitions needs partition_by, a window or listed partitions"
            raise _fail(msg)
        if partitions and window is not None:
            msg = "replace_partitions takes either partitions or a window, not both"
            raise _fail(msg)
        if late == "accept":
            msg = "late_input=accept would write outside the replaced window; use fail or drop"
            raise _fail(msg)
    if strategy in ("append", "merge", "scd2") and not keys and not (strategy == "append" and spec.allow_duplicates):
        msg = f"{strategy} needs keys" + (
            " (or allow_duplicates: true to accept non-idempotent re-runs)" if strategy == "append" else ""
        )
        raise _fail(msg)
    if strategy == "scd2":
        if not tracked or not spec.effective:
            msg = "scd2 needs tracked columns and an effective column"
            raise _fail(msg)
        if set(keys) & set(tracked) or spec.effective in keys:
            msg = "scd2 keys, tracked columns and the effective column must be distinct"
            raise _fail(msg)
        if late == "accept":
            msg = "scd2 does not support late_input=accept (history corrections are out of scope)"
            raise _fail(msg)
        if len({spec.valid_from, spec.valid_to, spec.current}) != 3:  # noqa: PLR2004 - three generated columns
            msg = "valid_from, valid_to and current must be three different column names"
            raise _fail(msg)
    if strategy == "function" and not spec.returns:
        msg = "function needs returns (the SQL return type)"
        raise _fail(msg)
    return spec
