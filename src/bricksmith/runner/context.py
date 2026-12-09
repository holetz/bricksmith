"""The runtime task context: declared reads, guarded writes, nothing implicit."""

from __future__ import annotations

from typing import TYPE_CHECKING

from bricksmith.errors import AuthorizationError, ConfigError, ValidationError
from bricksmith.tasks.declaration import DATA, EXTERNAL, SLICEABLE, TEMPORAL

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from bricksmith.context import ExecutionContext
    from bricksmith.params import Period
    from bricksmith.plan.model import PlanEntry, Target
    from bricksmith.runner.io import ExternalProvider, Segments, TableIO
    from bricksmith.slicing import ExecutionSlice


class TaskContext:
    """Passed to the task callable; implements ``bricksmith.tasks.TaskReads`` plus ``write``.

    Reads resolve only references that the plan bound for this task. Writes resolve only the
    task's own targets, only declared operations, and protected targets only when granted.
    """

    def __init__(  # noqa: PLR0913 - the run's bindings, the last one keyword-only
        self,
        entry: PlanEntry,
        execution: ExecutionContext,
        table_io: TableIO,
        granted: frozenset[tuple[str, str]] = frozenset(),
        externals: ExternalProvider | None = None,
        *,
        reprocess: Sequence[str] = (),
        provenance: Mapping[str, str] | None = None,
        sandbox: Mapping[str, str] | None = None,
    ) -> None:
        """Bind the entry, the execution context, the I/O backend, the granted pairs and optional external I/O.

        ``reprocess`` lists the periods (or ``first..last`` ranges) this run rewrote, for the stability check.
        ``provenance`` (task, run, plan, revision) rides on every table write so the commit records its origin.
        ``sandbox`` (owner, change, expires) is the owner tag of a run on the sandbox target, stored with every write.
        """
        self.entry = entry
        self.execution = execution
        self.io = table_io
        self.writes: list[tuple[str, str]] = []
        self._granted = granted
        self._externals = externals
        self.reprocess = tuple(reprocess)
        self._provenance = dict(provenance) if provenance else None
        self._sandbox = dict(sandbox) if sandbox else None

    @property
    def task_id(self) -> str:
        """Return the task identity."""
        return self.entry.task_id

    @property
    def period(self) -> Period | None:
        """Return this run's processing period of a period task (``start``, ``end``, ``key``), else ``None``."""
        return self.entry.period

    @property
    def segments(self) -> Mapping[str, tuple[str, ...]]:
        """Return the segment values this run rebuilds (``{dimension: values}``); empty in a full run."""
        return dict(self.entry.segments)

    @property
    def slice(self) -> ExecutionSlice | None:
        """Return the execution slice of this run (``None`` when the project declares none)."""
        return self.execution.slice

    @property
    def variant(self) -> Mapping[str, object]:
        """Return the variant parameters of this task."""
        return self.entry.variant

    def _sliced(self, *names: str) -> tuple[tuple[str, tuple[str, ...]], ...]:
        """Return the ``(column, values)`` filter of the execution slice for a declared table, else nothing."""
        chosen = self.execution.slice if self.entry.slice_mode in ("", SLICEABLE) else None
        column = chosen.column_of(*names) if chosen is not None and not chosen.everything else None
        return ((column, chosen.values),) if chosen is not None and column is not None else ()

    def _read(self, kind: str, name: str, *, segmented: bool = False) -> object:
        for binding in self.entry.reads:
            if binding.kind == kind and binding.reference == name:
                filters = self._sliced(binding.reference, binding.physical, binding.staged_from)
                if segmented and self.entry.segments:
                    filters += self.entry.segments
                if filters:
                    return self._read_segment(binding.physical, filters)
                return self.io.read(binding.physical)
        msg = f"{self.task_id} read {kind} {name!r}, which the plan did not bind to this task"
        raise ValidationError(msg)

    def resolve(self, name: str) -> str:
        """Return the physical name the plan bound for the task output ``name`` (no read happens)."""
        for binding in self.entry.reads:
            if binding.kind == DATA and binding.reference == name:
                return binding.physical
        msg = f"{self.task_id} resolved {name!r}, which the plan did not bind to this task"
        raise ValidationError(msg)

    def _read_segment(self, physical: str, filters: Segments) -> object:
        reader = getattr(self.io, "read_segment", None)
        if not callable(reader):
            backend = type(self.io).__name__
            msg = f"{backend} cannot read by segment; read {physical!r} whole or use a backend with read_segment"
            raise ConfigError(msg)
        return reader(physical, filters)

    def read(self, name: str, *, segmented: bool = False) -> object:
        """Read an output of another task.

        A table the project declares under ``[slice.tables]`` is read filtered to the execution slice's values
        (whole under ``all``, and whole for a task declared ``combines-partitions`` or ``not-applicable``). With
        ``segmented`` in a segment rerun, only the rows whose segment columns hold the run's values are read (a table
        with none of the segment columns is refused); in a full run it reads every row.
        """
        return self._read(DATA, name, segmented=segmented)

    def read_external(self, name: str) -> object:
        """Read a resource the project does not produce, through the external provider when one is configured."""
        if self._externals is None:
            return self._read(EXTERNAL, name)
        for binding in self.entry.reads:
            if binding.kind == EXTERNAL and binding.reference == name:
                return self._externals.read_external(binding.physical)
        msg = f"{self.task_id} read external {name!r}, which the plan did not bind to this task"
        raise ValidationError(msg)

    def write_external(self, name: str, data: object) -> None:
        """Write ``data`` to an external sink the task declares in its ``external_sinks`` attribute."""
        if name not in self.entry.sinks:
            msg = f"{self.task_id} wrote external sink {name!r}, which the task did not declare in external_sinks"
            raise ValidationError(msg)
        if self._externals is None:
            msg = "no external provider is configured; pass externals= to run_plan"
            raise ConfigError(msg)
        self._externals.write_external(name, data)

    def read_state(self, name: str) -> object:
        """Read an earlier window or version of an output."""
        return self._read(TEMPORAL, name)

    def _target(self, name: str) -> Target:
        for target in self.entry.targets:
            if name in (target.name, target.name.rsplit(".", 1)[-1], target.physical):
                return target
        msg = f"{self.task_id} wrote {name!r}, which is not one of its targets"
        raise ValidationError(msg)

    def write(self, name: str, data: object, *, operation: str | None = None) -> None:
        """Write ``data`` to the task's own target ``name`` with a declared ``operation`` (default: the first).

        A target the project declares under ``[slice.tables]`` carries the execution slice as the ``slice`` option:
        the backend replaces only the slice's rows, refuses rows outside it and records the scope on the table.
        """
        target = self._target(name)
        chosen = operation or target.operations[0]
        if chosen not in target.operations:
            msg = f"operation {chosen!r} is not declared for {target.physical!r}"
            raise ValidationError(msg)
        if target.protected and (target.physical, chosen) not in self._granted:
            msg = f"{target.physical!r} is protected and {chosen!r} is not authorized"
            raise AuthorizationError(msg)
        granted = (target.physical, chosen) in self._granted
        options = {**target.options, "target": target.name, "protected": target.protected, "granted": granted}
        if self._provenance is not None:
            options["provenance"] = dict(self._provenance)
        if self._sandbox is not None:
            options["sandbox"] = dict(self._sandbox)
        scope = self.execution.slice if self.entry.slice_mode in ("", SLICEABLE) else None
        names = (target.name, target.name.rsplit(".", 1)[-1], target.physical, target.staged_from)
        column = scope.column_of(*names) if scope is not None else None
        if scope is not None and column is not None:
            options["slice"] = scope.scope(column)
        self.io.write(target.physical, data, operation=chosen, options=options)
        self.writes.append((target.physical, chosen))
