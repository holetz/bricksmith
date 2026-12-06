"""Period presence: the inspector a plan consults and the listing of periods missing from a range."""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

from bricksmith.errors import UsageError

if TYPE_CHECKING:
    from bricksmith.runner.io import TableIO


class PeriodInspector(Protocol):
    """Tells whether a period's slice of a table already holds rows; it never writes."""

    def has_rows(self, physical: str, column: str, key: str) -> bool:
        """Return whether ``physical`` exists and has a row with ``column`` equal to the period key."""
        ...


def inspector_of(table_io: TableIO) -> PeriodInspector:
    """Return ``table_io`` as a period inspector, or refuse when its backend cannot inspect tables."""
    if not callable(getattr(table_io, "has_rows", None)):
        msg = f"{type(table_io).__name__} cannot inspect periods; --skip-present needs a backend with has_rows"
        raise UsageError(msg)
    return table_io  # type: ignore[return-value]
