"""Export a bricksmith project as a neutral project description."""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

from bricksmith.description.model import (
    Column,
    DescribedEdge,
    DescribedJob,
    DescribedOutput,
    DescribedTask,
    ProjectDescription,
)
from bricksmith.errors import ValidationError

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

    from bricksmith.context import ExecutionContext
    from bricksmith.dab.spec import JobSpec
    from bricksmith.graph.model import TaskGraph, TaskNode


def _columns(node: TaskNode) -> tuple[Column, ...]:
    entries = node.metadata.get("schema")
    if not isinstance(entries, list):
        return ()
    columns: list[Column] = []
    for entry in cast("list[object]", entries):
        if isinstance(entry, dict):
            fields = cast("dict[str, object]", entry)
            comment = fields.get("comment")
            columns.append(
                Column(str(fields["name"]), str(fields.get("type") or ""), comment if isinstance(comment, str) else "")
            )
    return tuple(columns)


def export_description(
    graph: TaskGraph,
    jobs: tuple[JobSpec, ...] = (),
    durations: Mapping[str, float] | None = None,
    history: Mapping[str, Sequence[float]] | None = None,
) -> ProjectDescription:
    """Describe a valid graph, its jobs, the expected seconds per task id and each task's run history.

    ``durations`` maps a task id to expected seconds; ``history`` to the seconds of its successful runs, newest
    first. Columns come from the producer's declared schema when it is the only producer and writes one output. A
    graph with errors, or a duration or history for an unknown task, is refused.
    """
    if not graph.ok:
        msg = f"the task graph has {len(graph.errors)} error(s); run bricksmith tasks validate and fix them first"
        raise ValidationError(msg)
    nodes = {node.id: node for node in graph.tasks}
    seconds = dict(durations or {})
    runs = {task_id: tuple(float(item) for item in values) for task_id, values in (history or {}).items()}
    for what, named in (("durations", seconds), ("history", runs)):
        unknown = sorted(set(named) - set(nodes))
        if unknown:
            msg = f"{what} name unknown task(s): {', '.join(unknown)}"
            raise ValidationError(msg)
    tasks = tuple(
        DescribedTask(
            id=node.id,
            name=node.name,
            kind=node.kind,
            outputs=node.outputs,
            enabled=node.enabled,
            scope=node.scope,
            duration_seconds=float(seconds[node.id]) if node.id in seconds else None,
            path=node.path or None,
            line=node.line if node.path and node.line > 0 else None,
            history=runs.get(node.id, ()),
        )
        for node in graph.tasks
    )
    outputs: list[DescribedOutput] = []
    for output in graph.outputs:
        only = nodes[output.producers[0]] if len(output.producers) == 1 else None
        columns = _columns(only) if only is not None and len(only.outputs) == 1 else ()
        outputs.append(DescribedOutput(output.name, output.physical, output.producers, columns))
    edges = tuple(
        DescribedEdge(edge.consumer, edge.producer, edge.target, edge.reference, edge.kind, edge.provenance)
        for edge in graph.edges
    )
    described_jobs: tuple[DescribedJob, ...] = ()
    if jobs:
        from bricksmith.dab.jobs import job_members  # noqa: PLC0415 - the bundle layer only when jobs are declared

        members = job_members(graph, jobs)
        described_jobs = tuple(DescribedJob(spec.key, spec.name or spec.key, members[spec.key]) for spec in jobs)
    return ProjectDescription(tasks=tasks, outputs=tuple(outputs), edges=edges, jobs=described_jobs)


def export_project(
    root: Path | str = ".",
    *,
    context: ExecutionContext | None = None,
    durations: Mapping[str, float] | None = None,
    history: Mapping[str, Sequence[float]] | None = None,
) -> ProjectDescription:
    """Load the project under ``root`` offline (its graph and ``[jobs]``) and describe it."""
    from bricksmith.dab.spec import load_settings  # noqa: PLC0415 - keeps the description import light
    from bricksmith.graph.build import load_graph  # noqa: PLC0415

    graph = load_graph(root, context=context)
    return export_description(graph, load_settings(root).jobs, durations, history)
