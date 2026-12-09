"""The opt-in read fallback: bind reads the plan does not produce to the first read level that has them.

A target that declares ``read_fallback`` in ``bricksmith.toml`` gives the graph its read levels (the
target first, then the declared order). :func:`resolve_read_fallback` probes them through a
:class:`TableInspector` and records the choice in the plan's selection, so a reviewed plan re-validates
offline. Only data reads whose producer does not run are probed; writes never fall back.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Protocol

from bricksmith.plan.build import plan_again
from bricksmith.plan.model import RUN
from bricksmith.tasks.declaration import DATA

if TYPE_CHECKING:
    from collections.abc import Iterable

    from bricksmith.clients import Client
    from bricksmith.context import ExecutionContext
    from bricksmith.graph.model import TaskGraph
    from bricksmith.plan.model import Plan


class TableInspector(Protocol):
    """Tells whether a physical table exists; the only remote question the read fallback asks."""

    def exists(self, physical: str) -> bool:
        """Return whether ``physical`` (``catalog.schema.name``) exists."""
        ...


@dataclass(frozen=True)
class StaticInspector:
    """An inspector over a known set of table names (case-insensitive), for tests and offline review."""

    tables: frozenset[str]

    @classmethod
    def of(cls, names: Iterable[str]) -> StaticInspector:
        """Return an inspector that knows exactly ``names``."""
        return cls(frozenset(name.casefold() for name in names))

    def exists(self, physical: str) -> bool:
        """Return whether ``physical`` is one of the known names."""
        return physical.casefold() in self.tables


class WorkspaceInspector:
    """An inspector backed by the Unity Catalog ``tables.exists`` call of a workspace client."""

    def __init__(self, client: Client) -> None:
        """Wrap a ``databricks.sdk.WorkspaceClient`` (or anything with ``tables.exists(full_name=...)``)."""
        self._client = client

    @classmethod
    def from_context(cls, context: ExecutionContext) -> WorkspaceInspector:
        """Build the inspector from the explicit context's workspace client (the ``sdk`` extra)."""
        from bricksmith.clients import Clients  # noqa: PLC0415 - the SDK loads only when a probe is needed

        return cls(Clients(context).workspace())

    def exists(self, physical: str) -> bool:
        """Return whether the workspace has ``physical``."""
        return bool(self._client.tables.exists(full_name=physical).table_exists)


def fallback_candidates(plan: Plan, graph: TaskGraph) -> tuple[str, ...]:
    """Return the logical outputs that running tasks read but no running task of ``plan`` produces, sorted."""
    running = {entry.task_id.partition("@")[0] for entry in plan.entries if entry.action == RUN}  # batch: task@period
    found = {
        edge.target
        for edge in graph.edges
        if edge.kind == DATA
        and edge.consumer in running
        and edge.producer is not None
        and edge.producer not in running
        and edge.target is not None
    }
    return tuple(sorted(found))


def resolve_read_fallback(plan: Plan, graph: TaskGraph, inspector: TableInspector) -> Plan:
    """Return ``plan`` rebuilt with each candidate read bound to the first read level whose table exists.

    A graph without read levels returns ``plan`` unchanged. A candidate no level has is recorded with
    an empty level: the read stays on the active target and the plan carries a ``fallback_unresolved``
    warning.
    """
    if not graph.read_levels:
        return plan
    chosen: dict[str, str] = {}
    for logical in fallback_candidates(plan, graph):
        chosen[logical] = next(
            (
                level.name
                for level in graph.read_levels
                if logical in level.physical and inspector.exists(level.physical[logical])
            ),
            "",
        )
    selection = replace(plan.selection, fallback=tuple(sorted(chosen.items())))
    return plan_again(replace(plan, selection=selection), graph)
