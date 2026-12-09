"""Validate a task's output schema from its plan: build the frame, read its schema, run no action, write nothing.

Each selected table task's ``build(ctx)`` runs over a read-only backend. The returned frame's ``dtypes`` (resolved by
analysis, so a lazy Spark plan starts no job) are compared with the declared ``schema`` and with the live table. A
build that outlasts the timeout is flagged ``slow``: it did real work while planning.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Protocol

from bricksmith.errors import ValidationError
from bricksmith.runner.context import TaskContext
from bricksmith.runner.loader import load_task_class
from bricksmith.tasks.tables import Table, column_types, schema_problems

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from pathlib import Path

    from bricksmith.context import ExecutionContext
    from bricksmith.plan.model import Plan, PlanEntry
    from bricksmith.runner.io import TableIO
    from bricksmith.tasks.base import Task

OK = "ok"
MISMATCH = "mismatch"
SLOW = "slow"
FAILED = "failed"
SKIPPED = "skipped"
#: The states that pass validation.
PASSING = frozenset({OK, SKIPPED})
#: Seconds a build may take before it counts as real work during planning.
DEFAULT_TIMEOUT = 60.0


class SchemaReader(Protocol):
    """Reads the columns of a live table without changing it."""

    def columns(self, physical: str) -> Mapping[str, str] | None:
        """Return the table's column names and types, or ``None`` when it does not exist."""
        ...


class SparkSchemaReader:
    """Reads live column types through a Spark session, created on first use."""

    def __init__(self, session: Callable[[], Any]) -> None:
        """Keep the callable that returns the session."""
        self._session = session

    def columns(self, physical: str) -> Mapping[str, str] | None:
        """Return ``{name: type}`` of ``physical``, or ``None`` when the catalog has no such table."""
        spark = self._session()
        if not spark.catalog.tableExists(physical):
            return None
        return {str(name): str(kind) for name, kind in spark.table(physical).dtypes}


def reader_for(io: TableIO) -> SchemaReader | None:
    """Return a live-schema reader over the Spark session of ``io``, or ``None`` when the backend has none.

    The session is only touched when a column read happens, never here.
    """
    if getattr(type(io), "spark", None) is None:
        return None
    return SparkSchemaReader(lambda: io.spark)  # type: ignore[attr-defined]


class ReadOnlyTableIO:
    """Passes reads to ``inner`` and refuses every write."""

    def __init__(self, inner: TableIO) -> None:
        """Wrap the backend whose reads the build may use."""
        self.inner = inner

    def read(self, physical: str) -> object:
        """Return what the wrapped backend reads."""
        return self.inner.read(physical)

    def write(
        self,
        physical: str,
        data: object,  # noqa: ARG002 - interface
        *,
        operation: str,
        options: Mapping[str, object] | None = None,  # noqa: ARG002 - interface
    ) -> None:
        """Refuse: validating a plan writes nothing."""
        msg = f"validate-plan writes nothing; the task tried to {operation} {physical!r}"
        raise ValidationError(msg)


@dataclass(frozen=True)
class SchemaCheck:
    """The validation of one task: its state, the built columns and the problems against each side."""

    task_id: str
    state: str
    reason: str = ""
    seconds: float = 0.0
    columns: Mapping[str, str] = field(default_factory=dict)
    declared: tuple[str, ...] = ()
    live: tuple[str, ...] = ()
    live_exists: bool | None = None
    error: Mapping[str, str] | None = None

    @property
    def ok(self) -> bool:
        """Return whether the task passes (``ok`` or ``skipped``)."""
        return self.state in PASSING

    def to_dict(self) -> dict[str, object]:
        """Return the JSON form."""
        return {
            "task_id": self.task_id,
            "state": self.state,
            "reason": self.reason,
            "seconds": round(self.seconds, 3),
            "columns": dict(self.columns),
            "declared": list(self.declared),
            "live": list(self.live),
            "live_exists": self.live_exists,
            "error": dict(self.error) if self.error else None,
        }


def validate_plan_schemas(  # noqa: PLR0913 - the plan, its bindings and the run settings
    plan: Plan,
    root: Path,
    execution: ExecutionContext,
    table_io: TableIO,
    *,
    reader: SchemaReader | None = None,
    timeout: float = DEFAULT_TIMEOUT,
    loader: Callable[[Path, str, str], type[Task]] = load_task_class,
) -> tuple[SchemaCheck, ...]:
    """Validate the root tasks the plan runs, in plan order; nothing is written.

    ``reader`` gives the live table's columns; without one the live side is not compared.
    """
    if timeout <= 0:
        msg = f"timeout must be positive, got {timeout}"
        raise ValidationError(msg)
    io = ReadOnlyTableIO(table_io)
    return tuple(
        _check(entry, root, execution, io, reader=reader, timeout=timeout, loader=loader)
        for entry in plan.to_run
        if entry.selected_by == "root"
    )


def _check(  # noqa: PLR0913 - one entry with the run's bindings
    entry: PlanEntry,
    root: Path,
    execution: ExecutionContext,
    io: ReadOnlyTableIO,
    *,
    reader: SchemaReader | None,
    timeout: float,
    loader: Callable[[Path, str, str], type[Task]],
) -> SchemaCheck:
    started = time.monotonic()
    try:
        cls = loader(root, entry.path, entry.cls)
    except Exception as error:  # noqa: BLE001 - any import failure is reported for this task
        return SchemaCheck(entry.task_id, FAILED, "import failed", time.monotonic() - started, error=_error(error))
    if not issubclass(cls, Table):
        return SchemaCheck(entry.task_id, SKIPPED, "not a table task: no build or declared schema")
    ctx = TaskContext(entry, execution, io)
    done, frame, error = _build(cls, ctx, timeout)
    seconds = time.monotonic() - started
    if not done:
        reason = f"building the plan took longer than {timeout:g}s: the task does real work while planning"
        return SchemaCheck(entry.task_id, SLOW, reason, seconds)
    if error is not None:
        return SchemaCheck(entry.task_id, FAILED, "build raised", seconds, error=_error(error))
    dtypes = getattr(frame, "dtypes", None)
    if not isinstance(dtypes, list):
        reason = f"build must return a DataFrame with dtypes, got {type(frame).__name__}"
        return SchemaCheck(entry.task_id, FAILED, reason, seconds)
    built = {str(name): str(kind) for name, kind in dtypes}
    declared = tuple(schema_problems(column_types(cls.declaration.options), built))
    live, exists = _live(cls, entry, built, reader)
    state = MISMATCH if declared or live else OK
    reason = "" if state == OK else "the built schema differs from " + _sides(declared, live)
    return SchemaCheck(entry.task_id, state, reason, seconds, built, declared, live, exists)


def _build(cls: type[Table], ctx: TaskContext, timeout: float) -> tuple[bool, object, BaseException | None]:
    """Run ``build`` in a daemon thread; return whether it finished in ``timeout``, the frame and any error."""
    result: dict[str, object] = {}

    def target() -> None:
        try:
            result["frame"] = cls().build(ctx)
        except BaseException as error:  # noqa: BLE001 - reported to the caller
            result["error"] = error

    worker = threading.Thread(target=target, name=f"validate-plan:{ctx.task_id}", daemon=True)
    worker.start()
    worker.join(timeout)
    if worker.is_alive():
        return False, None, None
    error = result.get("error")
    return True, result.get("frame"), error if isinstance(error, BaseException) else None


def _live(
    cls: type[Table], entry: PlanEntry, built: Mapping[str, str], reader: SchemaReader | None
) -> tuple[tuple[str, ...], bool | None]:
    """Return the problems of ``built`` against the live table and whether it exists (``None``: not compared)."""
    if reader is None:
        return (), None
    columns = reader.columns(entry.targets[0].physical)
    if columns is None:
        return (), False
    generated = {str(getattr(cls, item)) for item in cls.generated_fields}
    expected = {name: kind for name, kind in columns.items() if name not in generated}
    return tuple(schema_problems(expected, built, label="live")), True


def _sides(declared: tuple[str, ...], live: tuple[str, ...]) -> str:
    sides = [name for name, problems in (("the declared schema", declared), ("the live table", live)) if problems]
    return " and ".join(sides)


def _error(error: BaseException) -> dict[str, str]:
    return {"type": type(error).__name__, "message": str(error)}
