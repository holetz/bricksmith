"""The ``project`` command group: export, check and print the schema of a neutral project description."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import TYPE_CHECKING, cast

from bricksmith.cli.common import context_from_args, emit, global_parent
from bricksmith.errors import EXIT_OK, UsageError, ValidationError

if TYPE_CHECKING:
    import argparse


def _durations(path: str | None) -> dict[str, float] | None:
    if path is None:
        return None
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        msg = f"--durations {path}: {error}"
        raise UsageError(msg) from error
    if not isinstance(data, dict):
        msg = f"--durations {path} must be a JSON object of task id to seconds"
        raise UsageError(msg)
    result: dict[str, float] = {}
    for key, value in cast("dict[str, object]", data).items():
        if isinstance(value, bool) or not isinstance(value, int | float) or value < 0:
            msg = f"--durations {path}: {key} must be a number of seconds, zero or more"
            raise ValidationError(msg)
        result[key] = float(value)
    return result


def _history(path: str | None, known: set[str]) -> dict[str, list[float]] | None:
    """Return the run log's per-task seconds for the tasks of the project; a task the log alone knows is dropped."""
    if path is None:
        return None
    from bricksmith.ops.runlog import read_runs  # noqa: PLC0415 - only with --history
    from bricksmith.runner.schedule import history_from_runs  # noqa: PLC0415

    if not Path(path).is_file():
        msg = f"--history {path}: no such run log"
        raise UsageError(msg)
    return {task_id: seconds for task_id, seconds in history_from_runs(read_runs(path)).items() if task_id in known}


def _export(args: argparse.Namespace) -> int:
    from bricksmith.description.export import export_project  # noqa: PLC0415 - keeps parser construction light
    from bricksmith.graph.build import load_graph  # noqa: PLC0415

    context = context_from_args(args) if getattr(args, "target", None) else None
    known = {task.id for task in load_graph(args.project, context=context).tasks} if args.history else set()
    description = export_project(
        args.project,
        context=context,
        durations=_durations(args.durations),
        history=_history(args.history, known),
    )
    text = description.to_json()
    if args.output is None:
        sys.stdout.write(text)
        return EXIT_OK
    Path(args.output).write_text(text, encoding="utf-8")
    payload: dict[str, object] = {
        "edges": len(description.edges),
        "jobs": len(description.jobs),
        "path": args.output,
        "tasks": len(description.tasks),
    }
    emit(args, payload, f"wrote {args.output}: {len(description.tasks)} tasks, {len(description.edges)} edges")
    return EXIT_OK


def _check(args: argparse.Namespace) -> int:
    from bricksmith.description.model import load_description  # noqa: PLC0415 - keeps parser construction light

    description = load_description(Path(args.file))
    counts = {
        "tasks": len(description.tasks),
        "outputs": len(description.outputs),
        "edges": len(description.edges),
        "jobs": len(description.jobs),
    }
    text = ", ".join(f"{count} {name}" for name, count in counts.items())
    emit(args, {"ok": True, **counts}, f"{args.file}: valid; {text}")
    return EXIT_OK


def _schema(_args: argparse.Namespace) -> int:
    from bricksmith.description.schema import description_schema  # noqa: PLC0415 - keeps parser construction light

    sys.stdout.write(json.dumps(description_schema(), indent=2, sort_keys=True) + "\n")
    return EXIT_OK


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Register ``project export``, ``check`` and ``schema``; all offline, none touches a workspace."""
    group = subparsers.add_parser(
        "project", help="export and check a neutral, versioned project description", parents=[global_parent()]
    )
    commands = group.add_subparsers(dest="command", required=True)
    export = commands.add_parser(
        "export", help="describe this project's tasks, outputs, edges and jobs as JSON", parents=[global_parent()]
    )
    export.add_argument("--project", default=".", help="project root holding bricksmith.toml (default: .)")
    export.add_argument("--output", help="file to write (default: standard output)")
    export.add_argument("--durations", help="JSON file mapping task id to expected seconds")
    export.add_argument("--history", help="run log (JSON lines) whose successful runs become each task's history")
    export.set_defaults(handler=_export)
    check = commands.add_parser(
        "check",
        help="load a description; exit 4 when it is invalid or of an unsupported version",
        parents=[global_parent()],
    )
    check.add_argument("file", help="the description JSON file")
    check.set_defaults(handler=_check)
    schema = commands.add_parser("schema", help="print the JSON Schema of the description", parents=[global_parent()])
    schema.set_defaults(handler=_schema)
