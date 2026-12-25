"""Stability in the run: declared targets for the plan, and the post-write check the worker calls.

The plan builder calls :func:`stability_targets` so the stability tables of a task appear as declared
``merge`` targets (plan review and dry runs list them). After the task function returns, the worker calls
:func:`run_stability`, which reads the written output through the run's table I/O, checks it, writes the
rows through the task context (only to the declared targets) and applies the gate.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

from bricksmith.clients import Clients
from bricksmith.monitor.adapter import is_rows
from bricksmith.monitor.errors import MonitorError
from bricksmith.monitor.lakebase import sync_after_serving
from bricksmith.monitor.retry import pause_before_retry
from bricksmith.monitor.settings import apply_stability, load_settings, utc_today
from bricksmith.monitor.stability.config import NotifyPolicy, StabilityConfig, parse_declarations
from bricksmith.monitor.stability.engine import (
    ERROR,
    MemoryStore,
    Outcome,
    StabilityGateError,
    check,
    error_outcome,
)
from bricksmith.monitor.stability.rulestable import load_rules
from bricksmith.monitor.stability.serving import serving_statements
from bricksmith.monitor.stability.tables import (
    ALERTS,
    HISTORY_KINDS,
    KINDS,
    REVISIONS,
    SCHEMAS,
    merge_rows,
    table_name,
    to_frame,
    view_statements,
    write_options,
)
from bricksmith.monitor.views import execute_statement
from bricksmith.ops.redact import redact_text

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping, Sequence
    from pathlib import Path

    from bricksmith.monitor.stability.incident import Upstream
    from bricksmith.ops.notify import AlertNotifier
    from bricksmith.plan.model import PlanEntry, Target
    from bricksmith.runner.context import TaskContext

KEY = "stability"
ATTEMPTS = 3
_LOCKS: dict[str, threading.Lock] = {}
_GUARD = threading.Lock()


@dataclass(frozen=True)
class Declaration:
    """A validated declaration bound to the output it watches and the physical stability tables."""

    config: StabilityConfig
    output: str
    physical: str
    tables: dict[str, str]

    @property
    def dataset(self) -> str:
        """Return the dataset name: the declared one, else the output's physical name."""
        return self.config.dataset or self.physical


def resolve(value: object, outputs: Mapping[str, str], root: Path | None = None) -> tuple[Declaration, ...]:
    """Bind the ``stability`` options of a ``StabilityMonitor`` task to its outputs (``name -> physical``)."""
    found: list[Declaration] = []
    for config in parse_declarations(value, root):
        if config.output:
            names = [n for n, p in outputs.items() if config.output in (n, n.rsplit(".", 1)[-1], p)]
        else:
            names = list(outputs)
        if len(names) != 1:
            listed = ", ".join(sorted(outputs)) or "none"
            msg = f"stability: output must name exactly one task output ({listed}); got {config.output or '(none)'!r}"
            raise MonitorError(msg)
        physical = outputs[names[0]]
        scope = config.scope or physical.rsplit(".", 1)[0]
        if scope == physical:
            msg = f"stability: {physical!r} has no schema; declare scope as catalog.schema"
            raise MonitorError(msg)
        kinds = (*KINDS, *((REVISIONS,) if config.revision else ()), *(HISTORY_KINDS if config.history else ()))
        tables = {kind: table_name(scope, config.prefix, kind) for kind in kinds}
        found.append(Declaration(config, names[0], physical, tables))
    return tuple(found)


def stability_targets(
    options: Mapping[str, object], outputs: Mapping[str, str], target_type: type[Target], root: Path | None = None
) -> tuple[Target, ...]:
    """Return the declared ``merge`` targets of the stability tables (none without a ``stability`` key)."""
    if KEY not in options:
        return ()
    seen: dict[str, Target] = {}
    for declaration in resolve(options[KEY], outputs, root):
        for kind, physical in declaration.tables.items():
            if physical in outputs.values():
                msg = f"stability: {physical!r} is also a task output; choose another prefix or scope"
                raise MonitorError(msg)
            seen.setdefault(
                physical, target_type(physical, physical, ("merge",), protected=False, options=write_options(kind))
            )
    return tuple(seen[p] for p in sorted(seen))


def declarations(entry: PlanEntry, root: Path | None = None) -> tuple[Declaration, ...]:
    """Return the declarations of a plan entry (read back from its output targets' options)."""
    outputs = {
        t.name: t.physical
        for t in entry.targets
        if "stability_table" not in t.options and "model_monitoring_table" not in t.options
    }
    for target in entry.targets:
        if KEY in target.options:
            return resolve(target.options[KEY], outputs, root)
    return ()


def _lock(physical: str) -> threading.Lock:
    with _GUARD:
        return _LOCKS.setdefault(physical, threading.Lock())


class _IOStore:
    """Reads stored rows of a dataset through the run's table I/O (Spark tables or in-memory lists)."""

    def __init__(self, ctx: TaskContext, tables: Mapping[str, str], spark: Any) -> None:  # noqa: ANN401 - session
        self.ctx = ctx
        self.tables = tables
        self.spark = spark

    def rows(  # noqa: PLR0913 - one keyword per storage filter
        self,
        kind: str,
        dataset: str,
        *,
        version: int | None = None,
        periods: Collection[str] | None = None,
        states: Collection[str] | None = None,
        columns: Collection[str] | None = None,
    ) -> list[dict[str, Any]]:
        physical = self.tables[kind]
        if self.spark is not None:
            if not self.spark.catalog.tableExists(physical):
                return []
            from pyspark.sql import functions as f  # noqa: PLC0415 - heavy integration  # pyright: ignore[reportMissingImports]

            frame = self.spark.table(physical).where(f.col("dataset") == f.lit(dataset))
            if version is not None:
                frame = frame.where(f.col("version") == f.lit(version))
            if periods is not None:
                frame = frame.where(f.col("period").isin(list(periods)))
            if states is not None:
                frame = frame.where(f.col("state").isin(list(states)))
            if columns is not None:
                frame = frame.where(f.col("column").isin(list(columns)))
            return [r.asDict() for r in frame.collect()]
        return MemoryStore({kind: self.memory(physical)}).rows(
            kind, dataset, version=version, periods=periods, states=states, columns=columns
        )

    def exists(self, kind: str) -> bool:
        physical = self.tables[kind]
        if self.spark is not None:
            return bool(self.spark.catalog.tableExists(physical))
        try:
            self.ctx.io.read(physical)
        except Exception:  # noqa: BLE001 - any failure means the table is not there
            return False
        return True

    def lacks_columns(self, kind: str) -> bool:
        """Tell whether the stored table is older than its schema, so that a write would add columns to it."""
        if self.spark is None:
            return False
        return not set(SCHEMAS[kind]) <= set(self.spark.table(self.tables[kind]).columns)

    def memory(self, physical: str) -> list[dict[str, Any]]:
        try:
            stored = self.ctx.io.read(physical)
        except Exception:  # noqa: BLE001 - a missing table is an empty history
            return []
        return [dict(r) for r in stored] if is_rows(stored) else []  # type: ignore[union-attr]


def _write(ctx: TaskContext, store: _IOStore, kind: str, rows: Sequence[Mapping[str, Any]]) -> None:
    physical = store.tables[kind]
    with _lock(physical):
        for attempt in range(1, ATTEMPTS + 1):
            try:
                if store.spark is not None:
                    data: object = to_frame(store.spark, kind, rows)
                else:
                    data = merge_rows(kind, store.memory(physical), rows)
                ctx.write(physical, data, operation="merge")
            except Exception as error:
                pause = pause_before_retry(error, attempt)
                if pause is None or attempt == ATTEMPTS:
                    raise
                time.sleep(pause)
            else:
                return


def _write_tables(ctx: TaskContext, store: _IOStore, tables: Mapping[str, Sequence[Mapping[str, Any]]]) -> None:
    """Write the rows of a check to every declared table.

    An empty write creates the table for the dashboards, and brings an alerts table made by an earlier release to the
    columns the views read.
    """
    for kind, rows in tables.items():
        if rows or not store.exists(kind) or (kind == ALERTS and store.lacks_columns(kind)):
            _write(ctx, store, kind, rows)


def delta_version(spark: Any, physical: str) -> int | None:  # noqa: ANN401 - a Spark session
    """Return the latest Delta version of ``physical``, or ``None`` when it cannot be read (not Delta, no access)."""
    if spark is None:
        return None
    try:
        rows = spark.sql(f"DESCRIBE HISTORY {physical} LIMIT 1").collect()
        return int(rows[0]["version"]) if rows else None
    except Exception:  # noqa: BLE001 - the version is a record, never a reason to fail the check
        return None


def create_views(spark: Any, declaration: Declaration) -> list[str]:  # noqa: ANN401 - a Spark session
    """Create the dashboard views of a declaration with ``views`` on; return the errors of the views that failed.

    The statements are ``CREATE OR REPLACE VIEW``, and a view that already carries the current definition is left
    untouched, so tasks sharing the scope do not replace views each other reads. A failure is returned, never raised:
    the rows are already stored and a dashboard view cannot fail the check.
    """
    config = declaration.config
    if not config.views or spark is None:
        return []
    scope = config.scope or declaration.physical.rsplit(".", 1)[0]
    failed: list[str] = []
    for statement in view_statements(scope, config.prefix):
        try:
            execute_statement(spark, statement, SCHEMAS)
        except Exception as error:  # noqa: BLE001 - a view is a convenience, never a reason to fail the check
            failed.append(f"{statement.split(' AS', 1)[0].rsplit(' ', 1)[-1]}: {redact_text(str(error))}")
    return failed


def create_serving(spark: Any, declaration: Declaration, run_id: str) -> list[str]:  # noqa: ANN401 - a Spark session
    """Replace the serving tables of a declaration with ``serving`` on; return the errors of the statements that failed.

    The tables are read from the dashboard views, which the same call creates first. A failure is returned, never
    raised: the rows are already stored and the serving layer cannot fail the check.
    """
    config = declaration.config
    if not config.serving or spark is None:
        return []
    from datetime import UTC, datetime  # noqa: PLC0415 - tiny

    scope = config.scope or declaration.physical.rsplit(".", 1)[0]
    failed: list[str] = []
    try:
        statements = serving_statements(scope, config.prefix, run_id, datetime.now(UTC).isoformat(timespec="seconds"))
    except MonitorError as error:
        return [str(error)]
    for statement in statements:
        try:
            execute_statement(spark, statement, SCHEMAS)
        except Exception as error:  # noqa: BLE001 - serving is a read accelerator, never a reason to fail the check
            failed.append(f"{statement.split(' AS', 1)[0].rsplit(' ', 1)[-1]}: {redact_text(str(error))}")
    return failed


def sync_serving(declaration: Declaration, ctx: TaskContext) -> list[str]:
    """Start the snapshot sync of the Lakebase tables a declaration lists (``serving_sync``); return the failures.

    Called only once the serving tables were written. A failure is returned, never raised: the copy lags and the app
    answers from the warehouse until the next sync.
    """
    names = declaration.config.serving_sync
    if not names:
        return []
    try:
        workspace = Clients(ctx.execution).workspace()
    except Exception as error:  # noqa: BLE001 - no client, no sync: reported, never raised
        return [f"lakebase sync: {redact_text(str(error))}"]
    return [f"lakebase sync {error}" for error in sync_after_serving(names, workspace)]


def _resolved_config(
    ctx: TaskContext, declaration: Declaration, notifier: AlertNotifier | None, default: NotifyPolicy | None
) -> StabilityConfig:
    """Return the declaration's config with its rules and settings tables read and the run's delivery applied."""
    config = declaration.config
    if config.rules_table:
        config = replace(config, rules=load_rules(ctx.io, config.rules_table), rules_table="")
    if config.settings_table:
        rows = load_settings(ctx.io, config.settings_table)
        config = replace(apply_stability(config, rows, declaration.dataset, utc_today()), settings_table="")
    if notifier is None:
        return replace(config, notify=None)
    if config.notify is None:
        return replace(config, notify=default)
    return config


def _check_one(  # noqa: PLR0913 - the task's context, its declaration, the run's delivery and its upstream
    ctx: TaskContext,
    declaration: Declaration,
    run_id: str,
    notifier: AlertNotifier | None,
    default: NotifyPolicy | None,
    *,
    upstream: Sequence[Upstream] = (),
) -> Outcome:
    data = ctx.io.read(declaration.physical)
    spark = None if is_rows(data) else getattr(ctx.io, "spark", None) or getattr(data, "sparkSession", None)
    store = _IOStore(ctx, declaration.tables, spark)
    config = _resolved_config(ctx, declaration, notifier, default)
    result = check(
        data, config, store, dataset=declaration.dataset, run_id=run_id, task_id=ctx.task_id,
        physical=declaration.physical, reprocess=ctx.reprocess, skip_unknown=True,
        data_version=delta_version(spark, declaration.physical) if config.history else None, upstream=upstream,
    )  # fmt: skip
    _write_tables(ctx, store, {kind: result.tables[kind] for kind in declaration.tables})
    view_errors = create_views(spark, declaration)
    serving_errors = create_serving(spark, declaration, run_id)
    sync_errors = sync_serving(declaration, ctx) if spark is not None and not serving_errors else []
    if notifier is not None:
        for event in result.notifications:
            notifier.notify(event)  # never raises: delivery cannot fail the task, and runs after the rows are stored
    outcome = result.outcome
    if view_errors:
        outcome = replace(outcome, message=f"{outcome.message} (views not created: {'; '.join(view_errors)})")
    if serving_errors:
        outcome = replace(outcome, message=f"{outcome.message} (serving not written: {'; '.join(serving_errors)})")
    if sync_errors:
        outcome = replace(outcome, message=f"{outcome.message} ({'; '.join(sync_errors)})")
    return Outcome(**{**outcome.to_dict(), "output": declaration.output})


def run_stability(  # noqa: PLR0913 - the task's context, the run's delivery settings and its upstream incidents
    ctx: TaskContext,
    run_id: str,
    notifier: AlertNotifier | None = None,
    notify: NotifyPolicy | None = None,
    root: Path | None = None,
    *,
    upstream: Sequence[Upstream] = (),
) -> tuple[tuple[Outcome, ...], BaseException | None]:
    """Check every declared output of the task; return the outcomes and the error that fails the task, if any.

    With a ``notifier``, alerts that opened, escalated or recurred are delivered after the rows are written, under
    the declaration's ``notify`` policy or, when it declares none, the project's ``notify`` default. A relative rules
    file path resolves against the project ``root``. ``upstream`` holds the red incidents the tasks this one reads
    from left in the same run: an incident of the same period is labeled and, by default, silenced.
    """
    outcomes: list[Outcome] = []
    failure: BaseException | None = None
    for declaration in declarations(ctx.entry, root):
        try:
            outcome = _check_one(ctx, declaration, run_id, notifier, notify, upstream=upstream)
        except Exception as error:  # noqa: BLE001 - the error policy decides
            outcomes.append(error_outcome(declaration.dataset, error, declaration.output))
            if declaration.config.gate.on_error == "fail" and failure is None:
                failure = error
            continue
        outcomes.append(outcome)
        if outcome.failed and failure is None:
            failure = StabilityGateError(outcome.message)
    return tuple(outcomes), failure


def incidents_of(outcomes: Sequence[Outcome]) -> tuple[Upstream, ...]:
    """Return what downstream tasks need to know of ``outcomes``: the red incidents left, with their origin.

    A check counts when it ended with an open incident and a red result in its latest period. The origin is the
    check's own dataset, or the one it inherited when the incident was caused upstream.
    """
    from bricksmith.monitor.stability.incident import Upstream  # noqa: PLC0415 - keeps the hook import light

    return tuple(
        Upstream(o.dataset, o.latest_period, o.upstream or o.dataset) for o in outcomes if o.incident_id and o.red
    )


def summary_line(outcome: Mapping[str, Any]) -> str:
    """Return the one-line text summary of an outcome for the run summary."""
    if outcome.get("status") == ERROR:
        return f"  stability {outcome.get('dataset')}: error: {outcome.get('message')}"
    return f"  stability {outcome.get('status')}: {outcome.get('message')}"


__all__ = [
    "KEY",
    "SCHEMAS",
    "Declaration",
    "create_serving",
    "create_views",
    "declarations",
    "delta_version",
    "incidents_of",
    "resolve",
    "run_stability",
    "stability_targets",
    "summary_line",
    "sync_serving",
]
