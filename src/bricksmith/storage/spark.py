"""The Spark/Delta ``TableIO``: validate, report the plan, then mutate; reads never write."""

from __future__ import annotations

import logging
import threading
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from bricksmith.sandbox.tag import PROPERTY_PREFIX as SANDBOX_PREFIX
from bricksmith.storage.errors import EmptyInputError, UnsupportedError, WriteCheckError, WriteSpecError
from bricksmith.storage.history import current_version
from bricksmith.storage.plan import CHECK, GUARD, POST_CHECK, WritePlan, ensure_authorized, plan_write
from bricksmith.storage.provenance import USER_METADATA_CONF, WriteProvenance, property_statement
from bricksmith.storage.registry_sync import apply_registry_metadata
from bricksmith.storage.spec import OBJECT_STRATEGIES, WriteSpec, parse_write_spec
from bricksmith.storage.sql import INPUT, literal, quote

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Mapping, Sequence
    from pathlib import Path

    from bricksmith.context import ExecutionContext
    from bricksmith.evolution.planner import MigrationPlan
    from bricksmith.registry.constraints import ColumnConstraint
    from bricksmith.registry.model import Registry

LOG = logging.getLogger("bricksmith.storage")
_OPTIONAL_OBJECTS = {"materialized_view": "materialized views", "metric_view": "metric views"}
_UNSUPPORTED_MARKERS = ("not supported", "unsupported", "not available", "is not enabled", "pipelines")


@dataclass(frozen=True)
class HookEvent:
    """Passed to pre and post hooks: the plan and the Spark session (hooks must not hide writes)."""

    plan: WritePlan
    spark: Any


@dataclass(frozen=True)
class WriteResult:
    """Outcome of one write; ``version_before`` is the restore point for the recovery path."""

    target: str
    strategy: str
    state: str
    reason: str = ""
    version_before: int | None = None
    version_after: int | None = None

    def to_dict(self) -> dict[str, object]:
        """Return the serializable form."""
        return {
            "reason": self.reason,
            "state": self.state,
            "strategy": self.strategy,
            "target": self.target,
            "version_after": self.version_after,
            "version_before": self.version_before,
        }


@dataclass(frozen=True)
class Prepared:
    """A validated write: the spec, the final plan and the data to register."""

    spec: WriteSpec
    plan: WritePlan
    data: Any
    empty: bool
    skip: str = ""
    migration: MigrationPlan | None = None


Hook = "Callable[[HookEvent], None]"


def _provenance(opts: Mapping[str, object]) -> WriteProvenance | None:
    """Return the provenance the runner attached to the write options, if any."""
    declared = opts.get("provenance")
    return WriteProvenance.from_mapping(declared) if isinstance(declared, dict) else None


def _sandbox(opts: Mapping[str, object], strategy: str) -> dict[str, str] | None:
    """Return the sandbox owner tag the runner attached, for tables and views (other objects take no properties)."""
    declared = opts.get("sandbox")
    if not isinstance(declared, dict) or (strategy in OBJECT_STRATEGIES and strategy != "view"):
        return None
    return {str(key): str(value) for key, value in declared.items()}


def _sandbox_statement(target: str, tag: Mapping[str, str], strategy: str) -> str:
    """Return the ``ALTER`` that stores the sandbox tag as ``bricksmith.sandbox.*`` properties of ``target``."""
    kind = "VIEW" if strategy == "view" else "TABLE"
    pairs = ", ".join(f"{literal(SANDBOX_PREFIX + key)} = {literal(value)}" for key, value in sorted(tag.items()))
    return f"ALTER {kind} {quote(target)} SET TBLPROPERTIES ({pairs})"


def _slice_statement(target: str, opts: Mapping[str, object]) -> str:
    """Return the ``ALTER`` that records the execution slice of a write as ``bricksmith.slice.*`` table properties."""
    from bricksmith.runner.io import slice_properties  # noqa: PLC0415 - keep the import light

    scope = opts.get("slice")
    properties = slice_properties(scope if isinstance(scope, dict) else {})  # pyright: ignore[reportUnknownArgumentType]
    pairs = ", ".join(f"{literal(key)} = {literal(value)}" for key, value in sorted(properties.items()))
    return f"ALTER TABLE {quote(target)} SET TBLPROPERTIES ({pairs})"


class SparkTableIO:
    """Table I/O over a Spark session (Databricks Connect, serverless) with the write strategies.

    ``spark`` is a session or a zero-argument factory, so building the object never connects.
    ``registry`` (with ``registry_tables`` mapping a target name or physical name to a registry table)
    applies comments and properties after each successful table write.
    """

    def __init__(  # noqa: PLR0913 - one keyword per optional collaborator
        self,
        spark: Any,  # noqa: ANN401 - session or factory
        *,
        registry: Registry | None = None,
        registry_tables: Mapping[str, str] | None = None,
        pre_hooks: Sequence[Callable[[HookEvent], None]] = (),
        post_hooks: Sequence[Callable[[HookEvent], None]] = (),
        reporter: Callable[[WritePlan], None] | None = None,
    ) -> None:
        """Keep collaborators; nothing connects here."""
        self._spark_or_factory = spark
        self._session: Any = None
        self.registry = registry
        self.registry_tables = dict(registry_tables or {})
        self.pre_hooks = tuple(pre_hooks)
        self.post_hooks = tuple(post_hooks)
        self.reporter = reporter
        self.plans: list[WritePlan] = []
        self.results: list[WriteResult] = []
        self.migrations: list[MigrationPlan] = []
        self._stamp_lock = threading.Lock()
        self._metadata_refused = False

    @classmethod
    def for_context(cls, context: ExecutionContext, *, project_root: Path | str | None = None) -> SparkTableIO:
        """Build the backend for ``context``; the session is created on first use.

        With ``project_root``, the project's registry (``[registry]`` in ``bricksmith.toml``) is applied to
        every write whose logical target the registry declares.
        """
        from bricksmith.clients import Clients  # noqa: PLC0415 - keep import light

        clients = Clients(context)
        if project_root is None:
            return cls(clients.spark)
        from bricksmith.registry.project import project_registry  # noqa: PLC0415 - keep the root import light

        registry = project_registry(project_root)
        if registry is None:
            return cls(clients.spark)
        return cls(clients.spark, registry=registry, registry_tables={name: name for name in registry.tables})

    @property
    def spark(self) -> Any:  # noqa: ANN401 - Spark session
        """The session, created on first use."""
        if self._session is None:
            source = self._spark_or_factory
            self._session = source() if callable(source) and not hasattr(source, "sql") else source
        return self._session

    def read(self, physical: str) -> object:
        """Return the table or view as a DataFrame; reading never writes."""
        return self.spark.table(physical)

    def read_segment(self, physical: str, segments: Sequence[tuple[str, Sequence[str]]]) -> object:
        """Return the table filtered to the rows whose segment columns hold the selected values; never writes."""
        from bricksmith.runner.io import segment_filter  # noqa: PLC0415 - keep the import light
        from bricksmith.storage.sql import literal  # noqa: PLC0415

        frame = self.spark.table(physical)
        for dimension, values in segment_filter(physical, frame.columns, segments):
            frame = frame.filter(f"{quote(dimension)} IN ({', '.join(literal(v) for v in values)})")
        return frame

    def has_rows(self, physical: str, column: str, key: str) -> bool:
        """Return whether ``physical`` exists and holds a row with ``column = key``; reading never writes."""
        from bricksmith.storage.sql import equal  # noqa: PLC0415 - keep the import light

        if not self.spark.catalog.tableExists(physical):
            return False
        sql = f"SELECT 1 FROM {quote(physical)} WHERE {equal(column, key)} LIMIT 1"
        return bool(self.spark.sql(sql).collect())

    def stage(self, source: str, staging: str) -> None:
        """Replace ``staging`` with a deep clone of ``source`` (or drop it when ``source`` does not exist).

        The staging schema is created first when missing. A staged run calls this before a task writes
        ``staging``, so merges, appends and narrowed replaces apply to a full copy of the consumed table.
        """
        schema = staging.rsplit(".", 1)[0]
        self.spark.sql(f"CREATE SCHEMA IF NOT EXISTS {quote(schema)}")
        if self.spark.catalog.tableExists(source):
            self.spark.sql(f"CREATE OR REPLACE TABLE {quote(staging)} DEEP CLONE {quote(source)}")
        else:
            self.spark.sql(f"DROP TABLE IF EXISTS {quote(staging)}")
        LOG.info("staged %s from %s", staging, source)

    def explain(
        self, physical: str, data: object, *, operation: str, options: Mapping[str, object] | None = None
    ) -> WritePlan:
        """Return the plan for a write without running any check or mutation."""
        opts = self._resolved(physical, dict(options or {}))
        return self._prepare(physical, data, operation, opts).plan

    def write(
        self, physical: str, data: object, *, operation: str, options: Mapping[str, object] | None = None
    ) -> None:
        """Apply the strategy: protection, validation and checks first, then one reported mutation."""
        opts = self._resolved(physical, dict(options or {}))
        prepared = self._prepare(physical, data, operation, opts)
        result = self._execute(physical, prepared, opts)
        self.results.append(result)

    def _resolved(self, physical: str, opts: dict[str, object]) -> dict[str, object]:
        """Return ``opts`` with the registry references of the declared schema filled in; unchanged without any."""
        schema = opts.get("schema")
        entries = [c for c in schema if isinstance(c, dict)] if isinstance(schema, list) else []
        if not any(c.get("registry") is not None and not c.get("type") for c in entries):
            return opts
        if self.registry is None:
            msg = f"{physical}: the schema references the registry but this backend has none"
            raise WriteSpecError(msg)
        from bricksmith.registry.references import resolve_schema  # noqa: PLC0415 - keep the root import light

        resolved, unknown = resolve_schema(entries, self.registry, self._registry_table(physical, opts))
        if unknown:
            msg = f"{physical}: schema columns reference registry columns that do not exist: {unknown}"
            raise WriteSpecError(msg)
        return {**opts, "schema": resolved}

    def _prepare(self, physical: str, data: Any, operation: str, opts: dict[str, object]) -> Prepared:  # noqa: ANN401
        spec = parse_write_spec(opts, operation)
        protected, granted = opts.get("protected") is True, opts.get("granted") is True
        ensure_authorized(physical, spec.strategy, protected=protected, granted=granted)
        if spec.strategy in OBJECT_STRATEGIES:
            plan = plan_write(
                physical, spec, operation=spec.strategy, statement=data, protected=protected, granted=granted
            )
            return Prepared(spec, plan, None, empty=False)
        if not hasattr(data, "columns") or not hasattr(data, "createOrReplaceTempView"):
            msg = f"{spec.strategy} writes a Spark DataFrame, got {type(data).__name__}"
            raise WriteSpecError(msg)
        spark = self.spark
        exists = bool(spark.catalog.tableExists(physical))
        target_columns = list(spark.table(physical).columns) if exists else None
        migration = self._migration(physical, data, spec.strategy, opts) if exists else None
        if migration is not None and not migration.empty:
            target_columns = list(migration.projected_columns)
        empty = len(data.limit(1).collect()) == 0
        values: list[dict[str, object]] | None = None
        if spec.strategy == "replace_partitions" and spec.window is None and not spec.partitions:
            if empty:
                values = []
            else:
                rows = data.select(*spec.partition_by).distinct().collect()
                values = [{c: row[c] for c in spec.partition_by} for row in rows]
        skip = self._on_empty(physical, spec, values) if empty else ""
        plan = plan_write(
            physical,
            spec,
            operation=spec.strategy,
            input_columns=list(data.columns),
            target_columns=target_columns,
            partition_values=values,
            protected=protected,
            granted=granted,
            column_constraints=self._constraints(physical, opts, list(data.columns)),
        )
        if not empty and plan.input_filter and len(data.filter(plan.input_filter).limit(1).collect()) == 0:
            # late_input=drop leaves nothing: an unguarded REPLACE WHERE would wipe the window.
            empty = True
            skip = self._on_empty(physical, spec, values, dropped=True)
        return Prepared(spec, plan, data, empty, skip, migration)

    @staticmethod
    def _on_empty(
        physical: str, spec: WriteSpec, values: list[dict[str, object]] | None, *, dropped: bool = False
    ) -> str:
        """Apply ``on_empty`` to an empty input; return the skip reason, or ``""`` to write."""
        why = "every input row is before the window start and late_input=drop" if dropped else "the input is empty"
        if spec.on_empty == "fail":
            msg = f"{physical}: {why} and on_empty=fail; nothing was written"
            raise EmptyInputError(msg)
        if spec.on_empty == "skip":
            return f"{'late input dropped to empty' if dropped else 'empty input'}; on_empty=skip"
        if values == []:
            msg = "allow_empty with replace_partitions needs explicit partitions or a window"
            raise WriteSpecError(msg)
        return ""

    def _registry_table(self, physical: str, opts: Mapping[str, object]) -> str:
        """Return the registry table mapped to this write (by target name, then physical name), or ``""``."""
        return self.registry_tables.get(str(opts.get("target", ""))) or self.registry_tables.get(physical) or ""

    def _constraints(
        self, physical: str, opts: Mapping[str, object], columns: Sequence[str]
    ) -> tuple[ColumnConstraint, ...]:
        """Return the registry checks of the mapped table for the written ``columns``; none without a mapping."""
        name = self._registry_table(physical, opts)
        if self.registry is None or not name:
            return ()
        from bricksmith.registry.constraints import table_constraints  # noqa: PLC0415 - keep the root import light

        return table_constraints(self.registry, name, columns)

    def _migration(self, physical: str, data: Any, strategy: str, opts: dict[str, object]) -> MigrationPlan | None:  # noqa: ANN401
        """Plan the schema change a declared ``evolution`` policy allows; ``None`` without a policy."""
        if "evolution" not in opts:
            return None
        if strategy == "scd2":
            msg = "evolution is not supported for scd2 targets (generated history columns)"
            raise WriteSpecError(msg)
        from bricksmith.evolution.bridge import plan_for_write  # noqa: PLC0415 - keep the root import light

        return plan_for_write(self.spark, physical, data, opts)

    def _count(self, sql: str, view: str) -> int:
        return int(self.spark.sql(sql.replace(INPUT, quote(view))).collect()[0][0])

    def _check(self, step_sql: str, description: str, expect: int, view: str, *, post: bool) -> None:
        found = self._count(step_sql, view)
        if found != expect:
            tail = " (the write is already committed; see the recovery path)" if post else "; nothing was written"
            msg = f"check failed: {description}: found {found}, expected {expect}{tail}"
            raise WriteCheckError(msg)

    def _execute(self, physical: str, prepared: Prepared, opts: dict[str, object]) -> WriteResult:  # noqa: C901, PLR0912
        plan, spec = prepared.plan, prepared.spec
        if prepared.skip:
            self._report(plan)
            return WriteResult(physical, spec.strategy, "skipped", prepared.skip)
        spark = self.spark
        before = current_version(spark, physical)
        view = f"_bs_input_{uuid.uuid4().hex[:12]}"
        data = prepared.data
        if data is not None:
            if plan.input_filter:
                data = data.filter(plan.input_filter)
            data.createOrReplaceTempView(view)
        try:
            for step in plan.steps:
                if step.kind == GUARD and before is not None:
                    existing = int(spark.sql(f"SELECT count(*) FROM {quote(physical)}").collect()[0][0])
                    if existing:
                        self._report(plan)
                        return WriteResult(
                            physical, spec.strategy, "skipped", "static output already populated", before, before
                        )
                if step.kind == CHECK:
                    self._check(step.sql, step.description, step.expect, view, post=False)
            event = HookEvent(plan, spark)
            for hook in self.pre_hooks:
                hook(event)
            self._report(plan)
            stamp = _provenance(opts) if data is not None and spec.strategy not in OBJECT_STRATEGIES else None
            sandbox = _sandbox(opts, spec.strategy)
            with self._commit_metadata(stamp, sandbox):
                if prepared.migration is not None and not prepared.migration.empty:
                    from bricksmith.evolution.apply import apply_plan  # noqa: PLC0415 - keep the root import light

                    self.migrations.append(prepared.migration)
                    LOG.info("schema evolution %s: %d operation(s)", physical, len(prepared.migration.operations))
                    apply_plan(spark, prepared.migration)
                for step in plan.steps:
                    if step.mutates:
                        self._run(step.sql.replace(INPUT, quote(view)), spec.strategy)
                    elif step.kind == POST_CHECK:
                        self._check(step.sql, step.description, step.expect, view, post=True)
                if stamp is not None:
                    spark.sql(property_statement(physical, stamp))
                if sandbox is not None:
                    spark.sql(_sandbox_statement(physical, sandbox, spec.strategy))
                if spec.slice is not None:
                    spark.sql(_slice_statement(physical, opts))
            for hook in self.post_hooks:
                hook(event)
            if self.registry is not None and spec.strategy != "function":
                name = self._registry_table(physical, opts)
                if name:
                    apply_registry_metadata(spark, self.registry, name, physical)
        finally:
            if data is not None:
                spark.catalog.dropTempView(view)
        return WriteResult(physical, spec.strategy, "applied", "", before, current_version(spark, physical))

    @contextmanager
    def _commit_metadata(self, stamp: WriteProvenance | None, sandbox: Mapping[str, str] | None) -> Iterator[None]:
        """Hold the session's Delta ``userMetadata`` on ``stamp`` while the write commits (one write at a time).

        The setting is session-wide, so writes that carry provenance take turns for the committing section only.
        A ``sandbox`` owner tag rides beside the provenance under ``sandbox``.
        """
        if stamp is None:
            yield
            return
        with self._stamp_lock:
            armed = self._arm(stamp.to_metadata({"sandbox": dict(sandbox)} if sandbox else None))
            try:
                yield
            finally:
                if armed:
                    self.spark.conf.unset(USER_METADATA_CONF)

    def _arm(self, metadata: str) -> bool:
        """Set the commit metadata; ``False`` (once logged) where the session refuses the setting."""
        if not self._metadata_refused:
            try:
                self.spark.conf.set(USER_METADATA_CONF, metadata)
            except Exception as error:  # noqa: BLE001 - serverless refuses the setting with an AnalysisException
                self._metadata_refused = True
                first = str(error).strip().splitlines()[0][:200] if str(error).strip() else "refused"
                LOG.warning("commit metadata unavailable (%s); provenance is kept in table properties only", first)
            else:
                return True
        return False

    def _run(self, sql: str, strategy: str) -> None:
        try:
            self.spark.sql(sql)
        except Exception as error:
            text = str(error).lower()
            if strategy in _OPTIONAL_OBJECTS and any(m in text for m in _UNSUPPORTED_MARKERS):
                first = str(error).strip().splitlines()[0][:200] if str(error).strip() else "refused"
                msg = f"{_OPTIONAL_OBJECTS[strategy]} are not supported here: {first}"
                raise UnsupportedError(msg) from error
            raise

    def _report(self, plan: WritePlan) -> None:
        self.plans.append(plan)
        LOG.info("write plan %s %s: %d mutating step(s)", plan.strategy, plan.target, len(plan.mutating_steps))
        if self.reporter is not None:
            self.reporter(plan)
