"""Rebuild the in-memory task graph from a neutral description, so graph readers need no task classes."""

from __future__ import annotations

from typing import TYPE_CHECKING

from bricksmith.graph.model import AFTER, Edge, Output, TaskGraph, TaskNode

if TYPE_CHECKING:
    from bricksmith.description.model import DescribedTask, ProjectDescription


def _node(task: DescribedTask, after: tuple[str, ...]) -> TaskNode:
    catalog, _, schema = (task.scope or "").partition(".")
    return TaskNode(
        id=task.id,
        catalog=catalog,
        schema=schema,
        name=task.name,
        kind=task.kind,
        cls=task.name,
        path=task.path or "",
        line=task.line or 0,
        outputs=task.outputs,
        enabled=task.enabled,
        after=after,
    )


def graph_from_description(description: ProjectDescription) -> TaskGraph:
    """Return the graph a description states: its tasks, outputs and edges, with no diagnostics.

    Only what a description carries is filled: a task has no class, variant or metadata, and an edge has no source
    line. A task without a ``path`` keeps an empty one, so no changed file selects it.
    """
    after: dict[str, list[str]] = {}
    for edge in description.edges:
        if edge.kind == AFTER:
            after.setdefault(edge.consumer, []).append(edge.reference)
    paths = {task.id: task.path or "" for task in description.tasks}
    return TaskGraph(
        tasks=tuple(_node(task, tuple(sorted(after.get(task.id, ())))) for task in description.tasks),
        outputs=tuple(Output(item.name, item.physical, item.producers) for item in description.outputs),
        edges=tuple(
            Edge(e.consumer, e.reference, e.kind, e.origin, e.target, e.producer, paths[e.consumer], 0)
            for e in description.edges
        ),
    )
