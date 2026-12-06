"""The ``tasks`` command group: offline discovery, graph and validation."""

from __future__ import annotations

from typing import TYPE_CHECKING

from bricksmith.cli.common import context_from_args, emit, global_parent
from bricksmith.errors import EXIT_OK, EXIT_VALIDATION

if TYPE_CHECKING:
    import argparse

    from bricksmith.graph import TaskGraph


def _graph(args: argparse.Namespace) -> TaskGraph:
    from bricksmith.graph import load_graph  # noqa: PLC0415 - keeps parser construction light

    # Only an explicit --target changes names here; these commands stay offline and need no profile.
    return load_graph(args.project, context=context_from_args(args) if getattr(args, "target", None) else None)


def _list(args: argparse.Namespace) -> int:
    graph = _graph(args)
    lines = [
        f"{node.id}  kind={node.kind}  class={node.cls}  outputs={','.join(node.outputs) or '-'}"
        for node in graph.tasks
    ]
    emit(args, {"tasks": [node.to_dict() for node in graph.tasks]}, "\n".join(lines) or "no tasks found")
    return EXIT_OK


def _show(args: argparse.Namespace) -> int:
    graph = _graph(args)
    lines = [
        f"{edge.consumer} <- {edge.producer or edge.target or '?'}  ({edge.reference}; {edge.kind}, {edge.provenance})"
        for edge in graph.edges
    ]
    emit(args, graph.to_dict(), "\n".join(lines) or "no edges found")
    return EXIT_OK


def _validate(args: argparse.Namespace) -> int:
    graph = _graph(args)
    payload: dict[str, object] = {
        "diagnostics": [item.to_dict() for item in graph.diagnostics],
        "edges": len(graph.edges),
        "ok": graph.ok,
        "tasks": len(graph.tasks),
    }
    summary = f"{len(graph.tasks)} tasks, {len(graph.edges)} edges, {len(graph.errors)} errors"
    emit(args, payload, "\n".join([*(item.text() for item in graph.diagnostics), summary]))
    return EXIT_OK if graph.ok else EXIT_VALIDATION


def _diagram(args: argparse.Namespace) -> int:
    from pathlib import Path  # noqa: PLC0415 - keeps parser construction light

    from bricksmith.graph.diagram import diagram_data, render_html, write_diagram  # noqa: PLC0415

    graph = _graph(args)
    path = Path(args.output)
    write_diagram(path, render_html(graph), force=args.force)
    columns = diagram_data(graph)["columns"]
    payload: dict[str, object] = {
        "edges": len(graph.edges),
        "layers": columns,
        "path": str(path),
        "tasks": len(graph.tasks),
    }
    emit(args, payload, f"wrote {path}: {len(graph.tasks)} tasks, {len(graph.edges)} edges, {columns} columns")
    return EXIT_OK


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Register ``tasks list``, ``tasks graph``, ``tasks validate`` and ``tasks diagram``; none makes a remote call."""
    group = subparsers.add_parser("tasks", help="discover tasks and inspect their graph", parents=[global_parent()])
    commands = group.add_subparsers(dest="command", required=True)
    for name, handler, text in (
        ("list", _list, "list discovered tasks"),
        ("graph", _show, "print the dependency graph with provenance"),
        ("validate", _validate, "validate the graph; exit 4 when it has errors"),
    ):
        command = commands.add_parser(name, help=text, parents=[global_parent()])
        command.add_argument("--project", default=".", help="project root holding bricksmith.toml (default: .)")
        command.set_defaults(handler=handler)
    diagram = commands.add_parser(
        "diagram", help="write the graph as one editable, self-contained HTML diagram", parents=[global_parent()]
    )
    diagram.add_argument("--project", default=".", help="project root holding bricksmith.toml (default: .)")
    diagram.add_argument("--output", default="task-graph.html", help="HTML file to write (default: task-graph.html)")
    diagram.add_argument("--force", action="store_true", help="replace a file that was edited or not generated here")
    diagram.set_defaults(handler=_diagram)
