"""The operations both monitors expose to a workspace surface.

Reads of status, alerts, actions and runs, and one write, the decision on an alert.

:class:`Operations` is the structural contract of :class:`bricksmith.monitor.stability.ops.Operations` and
:class:`bricksmith.monitor.model.ops.ModelOperations`; a surface depends on it and owns no query. :class:`Sql` is what
either needs of a SQL runner (see :mod:`bricksmith.monitor.stability.sql`).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

if TYPE_CHECKING:
    from collections.abc import Mapping

SERIES_LIMIT = 5000  # the most points one read of a series returns


@dataclass(frozen=True)
class SeriesRead:
    """The points of a series in ascending period order, and what the read's limit left out of it.

    ``since`` is empty when every point was read; otherwise it is the oldest period of ``points`` and older ones exist.
    ``partial`` says that this one period alone passes the limit: ``points`` then holds only its worst readings.
    """

    points: list[dict[str, Any]]
    since: str = ""
    partial: bool = False

    @property
    def cut(self) -> dict[str, Any] | None:
        """Return ``{"since", "partial"}`` for a surface to say, or ``None`` when the series is whole."""
        return {"since": self.since, "partial": self.partial} if self.since else None


def newest_periods(rows: list[dict[str, Any]], period: str) -> SeriesRead:
    """Build the read from ``rows`` in descending period order, fetched with one row more than :data:`SERIES_LIMIT`.

    The extra row tells a series of exactly the limit from a longer one. The oldest period of a cut read is dropped
    when the limit split it, so every period returned is whole; the only period of a read is kept and marked partial.
    """
    if len(rows) <= SERIES_LIMIT:
        return SeriesRead(rows[::-1])
    kept, first_out = rows[:SERIES_LIMIT], rows[SERIES_LIMIT][period]
    whole = [r for r in kept if r[period] != first_out]
    points = (whole or kept)[::-1]
    return SeriesRead(points, str(points[0][period]), partial=not whole)


class Sql(Protocol):
    """What the operations need of a SQL runner."""

    def run(self, statement: str, params: Mapping[str, object] | None = None) -> list[dict[str, Any]]:
        """Execute ``statement`` with named ``params`` and return its rows."""
        ...


@runtime_checkable
class Operations(Protocol):
    """Read and decide on the monitoring tables of one scope through a warehouse."""

    def status(self) -> list[dict[str, Any]]:
        """Return one row per monitored entity with its status (worst first)."""
        ...

    def alerts(self, name: str | None = None, /) -> list[dict[str, Any]]:
        """Return the open alerts with their latest action, of one entity or of all."""
        ...

    def actions(self, name: str | None = None, /) -> list[dict[str, Any]]:
        """Return the action history, newest first."""
        ...

    def runs(self, name: str | None = None, /, limit: int = 20) -> list[dict[str, Any]]:
        """Return the latest runs, newest first."""
        ...

    def decide(
        self, name: str, /, *, alert_id: str, action: str, reason: str, author: str, **extra: str
    ) -> dict[str, Any]:
        """Append a human action on an alert of the entity ``name`` and return the row written."""
        ...


__all__ = ["SERIES_LIMIT", "Operations", "SeriesRead", "Sql", "newest_periods"]
