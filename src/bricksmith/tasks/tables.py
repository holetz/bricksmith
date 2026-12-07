"""Data object bases: tables with one subclass per write strategy, plus views and SQL functions.

Standard library only at import time. Each base translates its typed attributes into the write
options that :func:`bricksmith.storage.spec.parse_write_spec` validates, so storage keeps owning its
rules and a declaration fails the same way at discovery and at import.
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING, ClassVar, cast

from bricksmith.errors import ValidationError
from bricksmith.tasks.base import Task, kind_of
from bricksmith.tasks.declaration import FIELDS, TaskDeclaration, make_declaration
from bricksmith.tasks.sqltext import placeholders, substitute_placeholders

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from bricksmith.runner.context import TaskContext

type ColumnSpec = str | Mapping[str, object]

#: Attributes every ``Table`` translates into write options.
TABLE_FIELDS = (
    "schema",
    "comment",
    "primary_key",
    "enforce_primary_key",
    "enforce_registry_constraints",
    "foreign_keys",
    "checks",
    "properties",
    "on_empty",
    "require_inputs",
    "optional_inputs",
    "input_checks",
    "target_checks",
    "evolution",
    "maintenance",
    "partition_by",
    "cluster_by",
    "owner",
    "tags",
    "grants",
    "masks",
    "row_filter",
)
#: Name-keyed attributes kept in declaration order, with the key a plain text value stands for.
_ORDERED = {"schema": "type", "dimensions": "expr", "measures": "expr"}
_COLUMN_KEYS = frozenset({"type", "nullable", "comment", "tags", "registry"})


def _fail(subject: str, message: str) -> ValidationError:
    return ValidationError(f"{subject}: {message}")


def _texts(value: object, what: str, subject: str) -> dict[str, str]:
    if not isinstance(value, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in value.items()):
        msg = f"{what} must be a mapping of text to text, got {value!r}"
        raise _fail(subject, msg)
    return {str(k): str(v) for k, v in value.items()}


def _column_type(column: str, spec: object, subject: str) -> str:
    """Validate one ``schema`` entry and return its type text."""
    if isinstance(spec, str):
        raw: object = spec
    elif isinstance(spec, dict):
        extra = sorted(set(spec) - _COLUMN_KEYS)
        if extra:
            msg = f"schema column {column!r} has unknown keys {extra}; use {', '.join(sorted(_COLUMN_KEYS))}"
            raise _fail(subject, msg)
        raw = spec.get("type")
        reference = spec.get("registry")
        if reference is not None and not (reference is True or (isinstance(reference, str) and reference.strip())):
            msg = f"schema column {column!r}: registry must be True or the name of a registry column"
            raise _fail(subject, msg)
        if reference is not None and raw is None:
            raw = ""  # the type is inherited from the registry
        if not isinstance(spec.get("nullable", True), bool) or not isinstance(spec.get("comment", ""), str):
            msg = f"schema column {column!r}: nullable must be True or False and comment text"
            raise _fail(subject, msg)
        _texts(spec.get("tags", {}), f"schema column {column!r} tags", subject)
    else:
        raw = None
    inherited = isinstance(spec, dict) and spec.get("registry") is not None and raw == ""
    if not isinstance(raw, str) or (not raw.strip() and not inherited):
        msg = f"schema column {column!r} needs a type string or a mapping with a type"
        raise _fail(subject, msg)
    if inherited:
        return raw
    from bricksmith.evolution.types import parse_type  # noqa: PLC0415 - keep the tasks import light

    parse_type(raw)
    return raw


def column_types(options: Mapping[str, object]) -> dict[str, str]:
    """Return the declared ``options["schema"]`` (ordered ``{"name", "type", ...}`` entries) as name to type.

    A column that only references the registry has no type of its own and maps to an empty string.
    """
    columns = cast("list[Mapping[str, object]]", options.get("schema") or [])
    return {str(column["name"]): str(column.get("type", "")) for column in columns}


def _check_schema(values: Mapping[str, object], subject: str) -> list[str]:
    """Validate ``schema``, ``checks``, ``properties`` and ``comment``; return the column names."""
    schema = values.get("schema")
    if not isinstance(schema, dict) or not schema:
        msg = "a table declares schema: a mapping of column name to a type or {type, nullable, comment, tags}"
        raise _fail(subject, msg)
    columns = [str(name) for name in schema]
    for name, spec in schema.items():
        if not isinstance(name, str) or not name.isidentifier():
            msg = f"schema column {name!r} is not a plain column name"
            raise _fail(subject, msg)
        _column_type(name, spec, subject)
    for item in ("checks", "properties"):
        if values.get(item) is not None:
            _texts(values[item], item, subject)
    comment = values.get("comment")
    if comment is not None and not isinstance(comment, str):
        msg = f"comment must be text, got {comment!r}"
        raise _fail(subject, msg)
    return columns


def _named_columns(options: Mapping[str, object]) -> dict[str, list[str]]:
    named: dict[str, list[str]] = {}
    for item in ("primary_key", "keys", "partition_by", "cluster_by", "tracked", "update_columns", "effective"):
        value = options.get(item)
        if isinstance(value, str) and value != "auto":
            named[item] = [value]
        elif isinstance(value, list):
            named[item] = [str(column) for column in value]
    window = options.get("window")
    if isinstance(window, dict) and isinstance(window.get("column"), str):
        named["window column"] = [str(window["column"])]
    return named


def _foreign_key_references(values: Mapping[str, object]) -> list[str]:
    """Return the task outputs the declared foreign keys reference, in order; storage reports a malformed entry."""
    raw = values.get("foreign_keys")
    entries = cast("dict[object, object]", raw).values() if isinstance(raw, dict) else ()
    found: list[str] = []
    for key in entries:
        reference = cast("dict[str, object]", key).get("references") if isinstance(key, dict) else None
        if isinstance(reference, str) and reference.strip() and reference not in found:
            found.append(reference)
    return found


def _with_foreign_key_reads(values: Mapping[str, object]) -> Mapping[str, object]:
    """Add every output a foreign key references to ``reads``, so the referenced table is produced first."""
    references = _foreign_key_references(values)
    if not references:
        return values
    raw = values.get("reads") or ()
    current = [raw] if isinstance(raw, str) else [str(item) for item in cast("Sequence[object]", raw)]
    return {**values, "reads": [*current, *(name for name in references if name not in current)]}


def _validate_input_guard(options: Mapping[str, object], subject: str) -> None:
    required = options.get("require_inputs")
    if required is not None and not isinstance(required, bool):
        msg = f"require_inputs must be True or False, got {required!r}"
        raise _fail(subject, msg)
    optional = options.get("optional_inputs")
    items = [optional] if isinstance(optional, str) else optional
    if items is not None and not (isinstance(items, list) and all(isinstance(i, str) and i for i in items)):
        msg = f"optional_inputs must be a name or a list of names, got {optional!r}"
        raise _fail(subject, msg)


def _validate_policies(options: Mapping[str, object]) -> None:
    from bricksmith.evolution.maintenance import parse_maintenance  # noqa: PLC0415 - keep the tasks import light
    from bricksmith.evolution.planner import parse_policy  # noqa: PLC0415 - keep the tasks import light

    for item, parse in (("evolution", parse_policy), ("maintenance", parse_maintenance)):
        value = options.get(item)
        if value is not None and not isinstance(value, dict):
            msg = f"{item} must be a mapping, got {value!r}"
            raise ValidationError(msg)
        parse(value)


class Table(Task, builtin=True):
    """A table built by ``build(self, ctx)``, checked against ``schema`` and written by its strategy.

    Abstract: derive from a strategy base. ``schema`` maps each column to a type string or to
    ``{"type", "nullable", "comment", "tags"}``. ``comment``, ``primary_key``, ``checks`` and
    ``properties`` describe the table; ``foreign_keys`` maps a constraint name to ``{"columns",
    "references", "ref_columns"}``, where ``references`` names another task's output (read first)
    and ``ref_columns`` defaults to that table's primary key; ``on_empty``, ``input_checks``, ``target_checks``,
    ``evolution`` and ``maintenance`` are the write policies. ``require_inputs = False`` exempts the task from the
    runner's input guard and ``optional_inputs`` lists the reads (name or physical table) it never checks.
    The layout is ``partition_by`` or ``cluster_by`` (a column list or ``"auto"``), never both.
    ``owner`` (a logical principal), ``tags``, ``grants`` (principal to privileges) and the columns' ``tags``
    are governance controls; declared ``masks`` (column to function) and ``row_filter`` are applied to the table.
    A declared ``primary_key`` and the registry's column checks are enforced on the input before every write;
    ``enforce_primary_key = False`` and ``enforce_registry_constraints = False`` opt a table out.
    """

    declaration_fields: ClassVar[tuple[str, ...]] = (*FIELDS, *TABLE_FIELDS)
    #: The storage strategy a concrete base writes with; empty on the abstract ``Table``.
    write_strategy: ClassVar[str] = ""
    #: Columns the strategy adds to the written table; they are not part of the built frame.
    generated_fields: ClassVar[tuple[str, ...]] = ()

    schema: ClassVar[Mapping[str, ColumnSpec] | None] = None
    comment: ClassVar[str | None] = None
    primary_key: ClassVar[str | Sequence[str]] = ()
    enforce_primary_key: ClassVar[bool | None] = None
    enforce_registry_constraints: ClassVar[bool | None] = None
    foreign_keys: ClassVar[Mapping[str, Mapping[str, object]] | None] = None
    checks: ClassVar[Mapping[str, str] | None] = None
    properties: ClassVar[Mapping[str, str] | None] = None
    on_empty: ClassVar[str] = "fail"
    require_inputs: ClassVar[bool | None] = None
    optional_inputs: ClassVar[str | Sequence[str]] = ()
    input_checks: ClassVar[str | Sequence[str]] = ()
    target_checks: ClassVar[str | Sequence[str]] = ()
    evolution: ClassVar[Mapping[str, object] | None] = None
    maintenance: ClassVar[Mapping[str, object] | None] = None
    partition_by: ClassVar[str | Sequence[str]] = ()
    cluster_by: ClassVar[str | Sequence[str]] = ()
    owner: ClassVar[str | None] = None
    tags: ClassVar[Mapping[str, str] | None] = None
    grants: ClassVar[Mapping[str, str | Sequence[str]] | None] = None
    masks: ClassVar[Mapping[str, str] | None] = None
    row_filter: ClassVar[str | None] = None

    @classmethod
    def declare(cls, default_name: str, values: Mapping[str, object]) -> TaskDeclaration:
        """Validate the task fields, the schema and the strategy's write options."""
        subject = values.get("name") or default_name
        if not cls.write_strategy:
            msg = (
                f"{cls.__name__} is abstract; derive from OverwriteTable, StaticTable, SliceTable, "
                "MergeTable, AppendTable or Scd2Table"
            )
            raise _fail(str(subject), msg)
        values = _with_foreign_key_reads(values)
        columns = _check_schema(values, str(subject))
        options = write_options(cls, values)
        generated = [str(values[item]) for item in cls.generated_fields]
        clash = sorted(set(generated) & set(columns))
        if clash:
            msg = f"schema lists the generated {cls.write_strategy} columns {clash}; declare only the built columns"
            raise _fail(str(subject), msg)
        declaration = _declare(cls, default_name, values, options)
        own = sorted(set(_foreign_key_references(values)) & set(declaration.outputs))
        if own:
            msg = f"a foreign key references another task's table, not this task's own output {own}"
            raise _fail(declaration.name, msg)
        for item, named in _named_columns(declaration.options).items():
            unknown = sorted(set(named) - set(columns))
            if unknown:
                msg = f"{item} names columns that are not in schema: {unknown}"
                raise _fail(declaration.name, msg)
        if len(declaration.outputs) != 1:
            msg = f"a table writes exactly one output, got {list(declaration.outputs)}"
            raise _fail(declaration.name, msg)
        _validate_policies(declaration.options)
        _validate_input_guard(declaration.options, declaration.name)
        from bricksmith.governance.config import task_resource  # noqa: PLC0415 - keep the tasks import light

        task_resource(declaration.name, declaration.options)
        return declaration

    def build(self, ctx: TaskContext) -> object:
        """Return the frame to write; every concrete table overrides this."""
        raise NotImplementedError(type(self).__name__)

    def run(self, ctx: TaskContext) -> object:
        """Build the frame, check it against the declared schema and write it with the strategy.

        The declared schema is the validated ``options["schema"]``, which includes columns a base
        adds (a ``FeatureTable``'s features), not the raw ``schema`` attribute.
        """
        frame = self.build(ctx)
        check_frame(self.declaration.name, column_types(self.declaration.options), frame)
        ctx.write(ctx.entry.targets[0].name, frame)
        return frame


def write_options(base: type[Task], values: Mapping[str, object]) -> dict[str, object]:
    """Return the write options ``base`` translates from merged attribute ``values``.

    Unset attributes (``None`` and empty sequences) are left to the storage defaults.
    ``schema``, ``dimensions`` and ``measures`` become ordered lists of ``{"name", ...}`` entries,
    since option mappings are stored sorted.
    """
    options: dict[str, object] = {"write": getattr(base, "write_strategy", "")}
    for item in base.declaration_fields:
        value = values.get(item)
        if item not in FIELDS and value is not None and value not in ((), []):
            options[item] = value
    for item, key in _ORDERED.items():
        value = options.get(item)
        if isinstance(value, dict):
            options[item] = [
                {"name": name, **({key: spec} if isinstance(spec, str) else spec)} for name, spec in value.items()
            ]
    return options


def _declare(
    base: type[Task], default_name: str, values: Mapping[str, object], options: Mapping[str, object]
) -> TaskDeclaration:
    """Validate the task fields with ``options`` and the storage rules of the base's strategy."""
    from bricksmith.storage.spec import parse_write_spec  # noqa: PLC0415 - keep the tasks import light

    declaration = make_declaration(
        kind_of(base), default_name, {k: v for k, v in values.items() if k in FIELDS}, options=options
    )
    try:
        parse_write_spec(declaration.options)
    except ValidationError as error:
        raise _fail(declaration.name, error.message) from error
    return declaration


def check_frame(task: str, schema: Mapping[str, str], frame: object) -> None:
    """Fail when ``frame`` misses a declared column, has a wrong type or has an extra column.

    A declared type of ``""`` (a column that references the registry) is checked for presence only.
    """
    dtypes = getattr(frame, "dtypes", None)
    if not isinstance(dtypes, list):
        msg = f"{task}: build must return a DataFrame with dtypes, got {type(frame).__name__}"
        raise ValidationError(msg)
    problems = schema_problems(schema, {str(name): str(kind) for name, kind in dtypes})
    if problems:
        msg = f"{task}: the built frame does not match schema ({'; '.join(problems)})"
        raise ValidationError(msg)


def schema_problems(
    expected: Mapping[str, str], built: Mapping[str, str], *, label: str = "declared", found_label: str = "built"
) -> list[str]:
    """Return the ``missing``, ``wrong type`` and ``extra`` columns of ``built`` against ``expected``, else ``[]``.

    An expected type of ``""`` (a column that references the registry) is checked for presence only;
    ``label`` names the expected side and ``found_label`` the compared side in the wrong-type text.
    """
    from bricksmith.evolution.types import parse_type  # noqa: PLC0415 - keep the tasks import light

    missing = sorted(set(expected) - set(built))
    extra = sorted(set(built) - set(expected))
    wrong = [
        f"{column} ({label} {expected[column]}, {found_label} {built[column]})"
        for column in expected
        if column in built and expected[column] and parse_type(expected[column]) != parse_type(built[column])
    ]
    return [
        f"{name}: {', '.join(items)}"
        for name, items in (("missing", missing), ("wrong type", wrong), ("extra", extra))
        if items
    ]


class OverwriteTable(Table, builtin=True):
    """Replace the whole table on every run."""

    write_strategy = "overwrite"


class StaticTable(Table, builtin=True):
    """Write once: a populated table is skipped unless ``force = True``."""

    declaration_fields = (*Table.declaration_fields, "force")
    write_strategy = "static_refresh"
    force: ClassVar[bool] = False


#: The ``SliceTable`` attributes of a processing period; they travel as ``options["period"]``.
_PERIOD_FIELDS = ("period", "lag", "period_column", "period_start")


def _period_option(values: Mapping[str, object], subject: str) -> dict[str, object]:
    """Validate a slice's processing period and return ``{"type", "lag", "column"}``."""
    from bricksmith.params import require_period_type  # noqa: PLC0415 - keep the tasks import light

    try:
        period_type = require_period_type(values["period"])
    except ValidationError as error:
        raise _fail(subject, error.message) from error
    lag = values.get("lag", 1)
    if isinstance(lag, bool) or not isinstance(lag, int) or lag < 0:
        msg = f"lag must be a non-negative integer, got {lag!r}"
        raise _fail(subject, msg)
    if values.get("partitions") is not None or values.get("window") is not None:
        msg = "period computes the slice each run; do not also declare partitions or a window"
        raise _fail(subject, msg)
    partition_by = values.get("partition_by")
    layout = [partition_by] if isinstance(partition_by, str) else []
    if isinstance(partition_by, list | tuple):
        layout = [str(column) for column in partition_by]
    column = values.get("period_column") or (layout[0] if len(layout) == 1 else None)
    if not isinstance(column, str):
        msg = "period_column is required unless partition_by is a single column"
        raise _fail(subject, msg)
    if layout and layout != [column]:
        msg = f"a period table partitioned by {layout} must be partitioned by period_column {column!r} alone"
        raise _fail(subject, msg)
    period: dict[str, object] = {"column": column, "lag": lag, "type": period_type}
    start = values.get("period_start")
    if start is not None:
        from bricksmith.params import parse_date  # noqa: PLC0415 - keep the tasks import light

        try:
            period["start"] = parse_date(start, "period_start").isoformat()  # pyright: ignore[reportArgumentType]
        except ValidationError as error:
            raise _fail(subject, error.message) from error
    return period


class SliceTable(Table, builtin=True):
    """Replace one slice with ``REPLACE WHERE``, on any layout.

    The slice is a ``window`` (``{"column", "start", "end"}``), the listed ``partitions`` values,
    or the ``partition_by`` values present in the built frame. ``late_input`` is ``fail`` or ``drop``.
    With ``period`` (``day``, ``week_end``, ``month_end``, ``quarter_end`` or ``year_end``) the run
    computes the slice: the rows whose ``period_column`` (default: the single ``partition_by``
    column) equals the end of the task's period, ``lag`` periods (default 1) before the reference
    date's period when no period is given. ``period_start`` (an ISO date) is where the task's data
    begins: a plan for a period that ends before it is refused.
    """

    declaration_fields = (*Table.declaration_fields, "partitions", "window", "late_input", *_PERIOD_FIELDS)
    write_strategy = "replace_partitions"
    partitions: ClassVar[Sequence[Mapping[str, object]] | None] = None
    window: ClassVar[Mapping[str, str] | None] = None
    late_input: ClassVar[str] = "fail"
    period: ClassVar[str | None] = None
    lag: ClassVar[int] = 1
    period_column: ClassVar[str | None] = None
    period_start: ClassVar[str | None] = None

    @classmethod
    def declare(cls, default_name: str, values: Mapping[str, object]) -> TaskDeclaration:
        """Validate the slice; a period slice is declared with a sample slice and carries ``options["period"]``."""
        if values.get("period") is None:
            for field_name in ("period_column", "period_start"):
                if values.get(field_name) is not None:
                    msg = f"{field_name} needs period"
                    raise _fail(str(values.get("name") or default_name), msg)
            declaration = super().declare(default_name, values)
            options = {k: v for k, v in declaration.options.items() if k not in _PERIOD_FIELDS}
            return replace(declaration, options=options)
        period = _period_option(values, str(values.get("name") or default_name))
        column = str(period["column"])
        declaration = super().declare(default_name, {**values, "partitions": [{column: "1970-01-01"}]})
        schema = values.get("schema")
        if isinstance(schema, dict) and column not in schema:
            msg = f"period_column {column!r} is not in schema"
            raise _fail(declaration.name, msg)
        column_type = column_types(declaration.options).get(column)
        if column_type is not None and column_type.strip().lower() != "date":
            msg = f"period_column {column!r} must be declared as date in schema, got {column_type!r}"
            raise _fail(declaration.name, msg)
        options = {k: v for k, v in declaration.options.items() if k not in (*_PERIOD_FIELDS, "partitions")}
        return replace(declaration, options={**options, "period": period})


class MergeTable(Table, builtin=True):
    """Upsert on ``keys``: update ``update_columns`` (default every other column) and insert the rest."""

    declaration_fields = (*Table.declaration_fields, "keys", "update_columns", "window", "late_input")
    write_strategy = "merge"
    keys: ClassVar[str | Sequence[str]] = ()
    update_columns: ClassVar[str | Sequence[str]] = ()
    window: ClassVar[Mapping[str, str] | None] = None
    late_input: ClassVar[str] = "fail"


class FeatureTable(MergeTable, builtin=True):
    """A closing-based feature table: one row per ``entity_keys`` and ``closing``, merged on that key.

    ``features`` maps each name to ``{"description", "type", "owner", "default", "order"}`` and adds
    its column to ``schema``, which declares the entity keys and the closing (and ``closing_key``).
    ``frequency`` sets the closing calendar and ``availability_lag`` the periods after which a source
    closing becomes known. ``keys`` and ``partition_by`` (unless ``cluster_by`` is set) are implied.
    """

    declaration_fields = (
        *MergeTable.declaration_fields,
        "entity_keys",
        "closing",
        "frequency",
        "availability_lag",
        "features",
        "closing_key",
    )
    entity_keys: ClassVar[str | Sequence[str]] = ()
    closing: ClassVar[str] = "closing_date"
    frequency: ClassVar[str] = "monthly"
    availability_lag: ClassVar[int] = 0
    features: ClassVar[Mapping[str, Mapping[str, object]] | None] = None
    closing_key: ClassVar[str | None] = None

    @classmethod
    def declare(cls, default_name: str, values: Mapping[str, object]) -> TaskDeclaration:
        """Validate the feature definition, derive the table attributes it implies and declare the table."""
        from bricksmith.mlops.featurestore.config import METADATA_KEY, table_values  # noqa: PLC0415 - keep the tasks import light

        try:
            definition, merged = table_values(values)
        except ValidationError as error:
            raise _fail(str(values.get("name") or default_name), error.message) from error
        declaration = super().declare(default_name, merged)
        return replace(declaration, options={**declaration.options, METADATA_KEY: definition.to_dict()})


class AppendTable(Table, builtin=True):
    """Insert rows whose ``keys`` are absent, or every row with ``allow_duplicates = True``."""

    declaration_fields = (*Table.declaration_fields, "keys", "allow_duplicates", "window", "late_input")
    write_strategy = "append"
    keys: ClassVar[str | Sequence[str]] = ()
    allow_duplicates: ClassVar[bool] = False
    window: ClassVar[Mapping[str, str] | None] = None
    late_input: ClassVar[str] = "fail"


class Scd2Table(Table, builtin=True):
    """Keep type 2 history on ``keys``: a change in ``tracked`` at ``effective`` opens a new version.

    ``schema`` lists the built columns; ``valid_from``, ``valid_to`` and ``current`` are generated.
    """

    declaration_fields = (
        *Table.declaration_fields,
        "keys",
        "tracked",
        "effective",
        "valid_from",
        "valid_to",
        "current",
        "verify",
        "late_input",
    )
    write_strategy = "scd2"
    generated_fields = ("valid_from", "valid_to", "current")
    keys: ClassVar[str | Sequence[str]] = ()
    tracked: ClassVar[str | Sequence[str]] = ()
    effective: ClassVar[str | None] = None
    valid_from: ClassVar[str] = "valid_from"
    valid_to: ClassVar[str] = "valid_to"
    current: ClassVar[str] = "is_current"
    verify: ClassVar[bool] = True
    late_input: ClassVar[str] = "fail"


class _SqlObject(Task):
    """A SQL object whose ``build(self, ctx)`` returns its defining SQL text."""

    abstract = True
    write_strategy: ClassVar[str] = ""

    @classmethod
    def declare(cls, default_name: str, values: Mapping[str, object]) -> TaskDeclaration:
        """Validate the task fields and the object's options; a SQL object writes one output."""
        declaration = _declare(cls, default_name, values, write_options(cls, values))
        if len(declaration.outputs) != 1:
            msg = f"a {kind_of(cls)} writes exactly one output, got {list(declaration.outputs)}"
            raise _fail(declaration.name, msg)
        return declaration

    def build(self, ctx: TaskContext) -> str:
        """Return the defining SQL text; every concrete object overrides this."""
        raise NotImplementedError(type(self).__name__)

    def run(self, ctx: TaskContext) -> object:
        """Write the SQL text ``build`` returns."""
        statement = self.build(ctx)
        if isinstance(statement, str) and placeholders(statement):
            statement = substitute_placeholders(statement, ctx.resolve)
        ctx.write(ctx.entry.targets[0].name, statement)
        return statement


class View(_SqlObject, builtin=True):
    """Create or replace a view from the query ``build`` returns."""

    write_strategy = "view"


class MaterializedView(_SqlObject, builtin=True):
    """Create or replace a materialized view (where the workspace supports it)."""

    write_strategy = "materialized_view"


class SqlFunction(_SqlObject, builtin=True):
    """Create or replace a SQL function: ``params`` (SQL parameter list), ``returns`` and the body ``build`` returns."""

    declaration_fields = (*FIELDS, "params", "returns")
    write_strategy = "function"
    params: ClassVar[str] = ""
    returns: ClassVar[str | None] = None


class MetricView(_SqlObject, builtin=True):
    """A metric view whose body is rendered from typed attributes; it has no ``build``.

    ``source`` is a literal table, view or query; ``source_output`` instead names a task output
    (resolved to its physical name for the run, and added to the task's reads). ``dimensions`` and
    ``measures`` map a name to a SQL expression or to ``{"expr", "comment"}``; ``filter`` is a SQL
    boolean expression and ``joins`` a list of ``{"name", "source", "on"}`` or, for a task output,
    ``{"name", "output", "on"}``. A literal source's producer is declared in ``reads``.
    """

    declaration_fields = (*FIELDS, "source", "source_output", "dimensions", "measures", "filter", "joins")
    write_strategy = "metric_view"
    source: ClassVar[str | None] = None
    source_output: ClassVar[str | None] = None
    dimensions: ClassVar[Mapping[str, str | Mapping[str, str]] | None] = None
    measures: ClassVar[Mapping[str, str | Mapping[str, str]] | None] = None
    filter: ClassVar[str | None] = None
    joins: ClassVar[Sequence[Mapping[str, str]]] = ()

    @classmethod
    def declare(cls, default_name: str, values: Mapping[str, object]) -> TaskDeclaration:
        """Translate output references into sources and reads, then validate as any SQL object."""
        merged = dict(values)
        subject = str(values.get("name") or default_name)
        outputs: list[str] = []
        output = merged.get("source_output")
        if output is not None:
            if merged.get("source") is not None:
                msg = "declare source or source_output, not both"
                raise _fail(subject, msg)
            if not isinstance(output, str) or not output.strip():
                msg = f"source_output must be non-empty text, got {output!r}"
                raise _fail(subject, msg)
            merged["source"] = output
            outputs.append(output)
        joins = merged.get("joins") or ()
        if isinstance(joins, (list, tuple)):
            translated: list[object] = []
            for join in joins:
                if isinstance(join, dict) and "output" in join and "source" not in join:
                    reference = join["output"]
                    if not isinstance(reference, str) or not reference.strip():
                        msg = f"join output must be non-empty text, got {reference!r}"
                        raise _fail(subject, msg)
                    outputs.append(reference)
                    join = {("source" if key == "output" else key): value for key, value in join.items()}  # noqa: PLW2901
                translated.append(join)
            merged["joins"] = translated
        if outputs:
            raw = merged.get("reads") or ()
            current = [raw] if isinstance(raw, str) else list(cast("Sequence[str]", raw))
            merged["reads"] = [*current, *(name for name in outputs if name not in current)]
        merged.pop("source_output", None)
        return super().declare(default_name, merged)

    def run(self, ctx: TaskContext) -> object:
        """Write the metric view; storage renders its body, with output references resolved to physical names."""
        data: dict[str, object] | None = None
        resolved: dict[str, object] = {}
        if self.source_output:
            resolved["source"] = ctx.resolve(self.source_output)
        elif self.source and placeholders(self.source):
            resolved["source"] = substitute_placeholders(self.source, ctx.resolve)
        joins = {str(j["name"]): ctx.resolve(str(j["output"])) for j in self.joins if "output" in j}
        joins |= {
            str(j["name"]): substitute_placeholders(str(j["source"]), ctx.resolve)
            for j in self.joins
            if "output" not in j and placeholders(str(j.get("source", "")))
        }
        if joins:
            resolved["joins"] = joins
        if resolved:
            data = resolved
        ctx.write(ctx.entry.targets[0].name, data)
        return data
