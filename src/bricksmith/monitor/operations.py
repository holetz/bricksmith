"""The operations both monitors expose to a workspace surface.

Reads of status, alerts, actions and runs, and one write, the decision on an alert.

:class:`Operations` is the structural contract of :class:`bricksmith.monitor.stability.ops.Operations` and
:class:`bricksmith.monitor.model.ops.ModelOperations`; a surface depends on it and owns no query. :class:`Sql` is what
either needs of a SQL runner (see :mod:`bricksmith.monitor.stability.sql`).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

if TYPE_CHECKING:
    from collections.abc import Mapping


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


__all__ = ["Operations", "Sql"]
