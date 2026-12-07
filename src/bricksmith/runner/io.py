"""Table I/O seen by running tasks: a small interface, an in-memory fake and an unconfigured default."""

from __future__ import annotations

import threading
from typing import TYPE_CHECKING, Protocol

from bricksmith.errors import ConfigError, ValidationError

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence
    from pathlib import Path

    from bricksmith.context import ExecutionContext


class TableIO(Protocol):
    """Reads and writes physical tables; the Spark/Delta implementation is :class:`bricksmith.storage.SparkTableIO`.

    A backend that also offers ``stage(source, staging)`` (replace ``staging`` with a copy of ``source``, or
    drop it when ``source`` does not exist) can run staged plans; see :mod:`bricksmith.staging`.
    """

    def read(self, physical: str) -> object:
        """Return the content of the physical object."""
        ...

    def write(
        self, physical: str, data: object, *, operation: str, options: Mapping[str, object] | None = None
    ) -> None:
        """Apply ``operation`` (for example ``overwrite`` or ``merge``) with ``data``.

        ``options`` are the task's write options plus ``target``, ``protected`` and ``granted``.
        """
        ...


#: Segment dimensions and the values a segment rerun keeps, as ``(dimension, values)`` pairs.
type Segments = Sequence[tuple[str, Sequence[str]]]


def segment_filter(
    physical: str, columns: Iterable[str], segments: Segments
) -> tuple[tuple[str, tuple[str, ...]], ...]:
    """Return the segment dimensions ``physical`` carries, with their values; refuse a table that carries none.

    A table with some of the dimensions is filtered on those it has; one with none of them cannot be
    narrowed, so a ``segmented`` read of it is refused rather than returned whole.
    """
    present = set(columns)
    kept = tuple((dimension, tuple(values)) for dimension, values in segments if dimension in present)
    if not kept:
        names = ", ".join(dimension for dimension, _ in segments)
        msg = f"a segmented read of {physical!r} needs one of the segment columns {names}; read it whole instead"
        raise ValidationError(msg)
    return kept


def slice_properties(scope: Mapping[str, object]) -> dict[str, str]:
    """Return the ``bricksmith.slice.*`` table properties that record the scope of a write's ``slice`` option."""
    from bricksmith.slicing import ALL, PROPERTY_PREFIX  # noqa: PLC0415 - keep the import light

    values = scope.get("values")
    listed = [str(v) for v in values] if isinstance(values, list | tuple) else []  # pyright: ignore[reportUnknownVariableType]
    facts = {
        "dimension": str(scope.get("dimension", "")),
        "column": str(scope.get("column", "")),
        "values": ",".join(listed) or ALL,
        "selection": str(scope.get("selection", "")),
    }
    return {PROPERTY_PREFIX + key: value for key, value in facts.items()}


class ExternalProvider(Protocol):
    """Reads declared external inputs and writes declared external sinks (see ``bricksmith.io``)."""

    def read_external(self, name: str) -> object:
        """Return the bounded content of the external resource ``name``."""
        ...

    def write_external(self, name: str, data: object) -> None:
        """Deliver ``data`` to the external sink ``name``."""
        ...


class InMemoryTableIO:
    """Thread-safe fake backed by a dictionary; ``writes`` records every call in order.

    A write carrying a ``slice`` option replaces only the rows of the slice's values (refusing rows outside them)
    and keeps the scope in ``properties[physical]`` under the ``bricksmith.slice.*`` keys.
    """

    def __init__(self, tables: dict[str, object] | None = None) -> None:
        """Start with ``tables`` keyed by physical name."""
        self.tables: dict[str, object] = dict(tables or {})
        self.properties: dict[str, dict[str, str]] = {}
        self.writes: list[tuple[str, str]] = []
        self.reads: list[str] = []
        self.staged: list[tuple[str, str]] = []
        self._lock = threading.Lock()

    def read(self, physical: str) -> object:
        """Return the stored value or fail for an unknown table."""
        with self._lock:
            self.reads.append(physical)
            if physical not in self.tables:
                msg = f"table {physical!r} does not exist"
                raise ValidationError(msg)
            return self.tables[physical]

    def stage(self, source: str, staging: str) -> None:
        """Replace ``staging`` with a copy of ``source`` (rows and properties), or drop it when ``source`` is absent."""
        with self._lock:
            self.staged.append((source, staging))
            if source not in self.tables:
                self.tables.pop(staging, None)
                self.properties.pop(staging, None)
                return
            data = self.tables[source]
            self.tables[staging] = [dict(row) for row in data] if _is_rows(data) else data  # pyright: ignore[reportUnknownVariableType, reportGeneralTypeIssues]
            if source in self.properties:
                self.properties[staging] = dict(self.properties[source])
            else:
                self.properties.pop(staging, None)

    def read_segment(self, physical: str, segments: Segments) -> object:
        """Return the stored rows (mappings) whose segment columns hold one of the selected values."""
        data = self.read(physical)
        if not isinstance(data, list | tuple) or not all(isinstance(row, dict) for row in data):  # pyright: ignore[reportUnknownVariableType]
            msg = f"the in-memory table {physical!r} is not a list of rows; it cannot be read by segment"
            raise ValidationError(msg)
        rows: list[dict[str, object]] = list(data)  # pyright: ignore[reportUnknownArgumentType]
        columns = {column for row in rows for column in row}
        kept = segment_filter(physical, columns, segments)
        return [row for row in rows if all(str(row.get(d)) in values for d, values in kept)]

    def write(
        self,
        physical: str,
        data: object,
        *,
        operation: str,
        options: Mapping[str, object] | None = None,
    ) -> None:
        """Store ``data`` (within the slice of a ``slice`` option) and record the write."""
        scope = (options or {}).get("slice")
        with self._lock:
            if isinstance(scope, dict):
                data = self._narrowed(physical, data, scope)  # pyright: ignore[reportUnknownArgumentType]
                self.properties.setdefault(physical, {}).update(slice_properties(scope))  # pyright: ignore[reportUnknownArgumentType]
            self.tables[physical] = data
            self.writes.append((physical, operation))

    def _narrowed(self, physical: str, data: object, scope: Mapping[str, object]) -> object:
        """Return the table after replacing only the slice's rows with ``data``; refuse rows outside the slice."""
        values = scope.get("values")
        if not isinstance(values, list | tuple) or not values:
            return data
        column, kept = str(scope.get("column")), {str(v) for v in values}  # pyright: ignore[reportUnknownVariableType]
        rows = _rows(physical, data)
        outside = [row for row in rows if str(row.get(column)) not in kept]
        if outside:
            msg = f"{physical}: {len(outside)} row(s) lie outside the slice {column} in {sorted(kept)}; nothing written"
            raise ValidationError(msg)
        existing = self.tables.get(physical)
        others = [row for row in _rows(physical, existing) if str(row.get(column)) not in kept] if existing else []
        return others + rows


def _is_rows(data: object) -> bool:
    return isinstance(data, list | tuple) and all(isinstance(row, dict) for row in data)  # pyright: ignore[reportUnknownVariableType]


def _rows(physical: str, data: object) -> list[dict[str, object]]:
    if not isinstance(data, list | tuple) or not all(isinstance(row, dict) for row in data):  # pyright: ignore[reportUnknownVariableType]
        msg = f"the in-memory table {physical!r} is not a list of rows; it cannot be written by slice"
        raise ValidationError(msg)
    return list(data)  # pyright: ignore[reportUnknownArgumentType]


class UnconfiguredTableIO:
    """Default backend: fails on first use, so tasks that touch no table still run."""

    def read(self, physical: str) -> object:
        """Fail: no table backend is configured."""
        raise self._error(physical)

    def write(
        self,
        physical: str,
        data: object,  # noqa: ARG002 - interface
        *,
        operation: str,  # noqa: ARG002 - interface
        options: Mapping[str, object] | None = None,  # noqa: ARG002 - interface
    ) -> None:
        """Fail: no table backend is configured."""
        raise self._error(physical)

    @staticmethod
    def _error(physical: str) -> ConfigError:
        return ConfigError(f"no table I/O backend is configured; cannot reach {physical!r}")


def default_table_io(context: ExecutionContext, *, project_root: Path | str | None = None) -> TableIO:
    """Return the Spark/Delta table I/O for ``context``; the session is created on first use.

    With ``project_root``, the project's registry checks and comments apply to the writes it maps.
    """
    from bricksmith.storage.spark import SparkTableIO  # noqa: PLC0415 - heavy integrations load where used

    return SparkTableIO.for_context(context, project_root=project_root)
