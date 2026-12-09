"""Tool registry of the MCP server and the offline tools over a project root (graph, lineage, catalog)."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from bricksmith.errors import ValidationError

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from bricksmith.graph.model import TaskGraph

type Arguments = Mapping[str, Any]
type Handler = Callable[[Arguments], dict[str, Any]]

_TYPES: dict[str, type | tuple[type, ...]] = {"string": str, "integer": int, "number": (int, float), "boolean": bool}


class ArgumentError(ValueError):
    """The arguments of a tool call do not match its input schema (JSON-RPC invalid params)."""


@dataclass(frozen=True)
class Tool:
    """One tool: its name, description, JSON input schema and handler; read-only unless ``writes``.

    ``idempotent`` is false for a tool whose repeated call leaves a new trace (a Genie conversation). ``writes`` marks
    the one kind of tool that adds new files (the export); it never marks one that replaces or deletes.
    """

    name: str
    description: str
    properties: Mapping[str, Mapping[str, Any]]
    handler: Handler
    required: tuple[str, ...] = ()
    idempotent: bool = True
    writes: bool = False

    @property
    def input_schema(self) -> dict[str, Any]:
        """Return the JSON Schema of the arguments."""
        schema: dict[str, Any] = {
            "type": "object",
            "properties": {k: dict(v) for k, v in self.properties.items()},
            "additionalProperties": False,
        }
        if self.required:
            schema["required"] = list(self.required)
        return schema

    def describe(self) -> dict[str, Any]:
        """Return the ``tools/list`` entry."""
        return {
            "name": self.name,
            "description": self.description,
            "inputSchema": self.input_schema,
            "annotations": {
                "readOnlyHint": not self.writes,
                "destructiveHint": False,
                "idempotentHint": self.idempotent,
            },
        }

    def check(self, arguments: object) -> dict[str, Any]:
        """Return ``arguments`` checked against the schema, or raise :class:`ArgumentError`."""
        if arguments is None:
            arguments = {}
        if not isinstance(arguments, dict):
            msg = f"{self.name}: arguments must be an object"
            raise ArgumentError(msg)
        unknown = sorted(set(arguments) - set(self.properties))
        if unknown:
            msg = f"{self.name}: unknown argument(s) {', '.join(unknown)}"
            raise ArgumentError(msg)
        missing = [k for k in self.required if k not in arguments]
        if missing:
            msg = f"{self.name}: missing argument(s) {', '.join(missing)}"
            raise ArgumentError(msg)
        for key, value in arguments.items():
            expected = _TYPES[self.properties[key]["type"]]
            if (expected is not bool and isinstance(value, bool)) or not isinstance(value, expected):
                msg = f"{self.name}: {key} must be a {self.properties[key]['type']}"
                raise ArgumentError(msg)
        return dict(arguments)


def _graph(project: Path, description: Path | None = None) -> TaskGraph:
    if description is not None:
        from bricksmith.description.graph import graph_from_description  # noqa: PLC0415
        from bricksmith.description.model import load_description  # noqa: PLC0415 - read per call, so edits are seen

        return graph_from_description(load_description(description))
    from bricksmith.graph.build import load_graph  # noqa: PLC0415 - loaded per call, so project edits are seen

    if not (project / "bricksmith.toml").is_file():
        msg = f"{project / 'bricksmith.toml'} not found: --project must be a project root holding bricksmith.toml"
        raise ValidationError(msg)
    return load_graph(project)


def _diagnostics(graph: TaskGraph) -> list[dict[str, str]]:
    return [{"severity": d.severity, "code": d.code, "subject": d.subject, "message": d.message}
            for d in graph.diagnostics]  # fmt: skip


def _table_name(graph: TaskGraph, name: str) -> str:
    """Return the logical name of ``name`` (logical or physical, case-insensitive) or raise."""
    folded = name.casefold()
    for output in graph.outputs:
        if folded == output.name.casefold():
            return output.name
    for output in graph.outputs:
        if folded == output.physical.casefold():
            return output.name
    msg = f"no task writes the table {name!r}"
    raise ValidationError(msg)


def graph_lookup(project: Path, arguments: Arguments, description: Path | None = None) -> dict[str, Any]:
    """Return one task's node with its upstream and downstream tasks, or the task list without ``task``."""
    graph = _graph(project, description)
    task = arguments.get("task")
    if task is None:
        return {
            "tasks": [{"id": n.id, "kind": n.kind, "outputs": list(n.outputs)} for n in graph.tasks],
            "order": list(graph.order()) if graph.ok else [],
            "diagnostics": _diagnostics(graph),
        }
    node = graph.task(task)
    downstream = sorted({e.consumer for e in graph.edges if e.producer == node.id and e.consumer != node.id})
    return {
        "task": node.to_dict(),
        "upstream": list(graph.predecessors(node.id)),
        "downstream": downstream,
        "reads": [e.to_dict() for e in graph.edges if e.consumer == node.id],
    }


def lineage_lookup(project: Path, arguments: Arguments, description: Path | None = None) -> dict[str, Any]:
    """Return the producers and consumers of one table, by logical or physical name."""
    graph = _graph(project, description)
    name = _table_name(graph, str(arguments["table"]))
    output = next(o for o in graph.outputs if o.name == name)
    consumers = {e.consumer for e in graph.edges if e.target == name}
    upstream = {e.target for e in graph.edges if e.consumer in output.producers and e.target}
    downstream = {o.name for o in graph.outputs if consumers & set(o.producers)}
    return {
        "table": name,
        "physical": output.physical,
        "producers": list(output.producers),
        "consumers": sorted(consumers),
        "upstream_tables": sorted(upstream - {name}),
        "downstream_tables": sorted(downstream - {name}),
    }


def catalog_lookup(project: Path, arguments: Arguments, description: Path | None = None) -> dict[str, Any]:
    """Return one table's catalog entry (registry columns when a registry is found), or the table list."""
    from bricksmith.catalogdocs.model import build_catalog  # noqa: PLC0415 - loaded where used
    from bricksmith.catalogdocs.render import to_dict  # noqa: PLC0415 - loaded where used
    from bricksmith.registry.model import load_registry  # noqa: PLC0415
    from bricksmith.registry.project import project_registry  # noqa: PLC0415

    graph = _graph(project, description)
    path = arguments.get("registry")
    registry = load_registry(project / path) if path else project_registry(project)
    report = to_dict(build_catalog(graph, registry))
    tables: list[dict[str, Any]] = report["tables"]  # type: ignore[assignment]
    table = arguments.get("table")
    if table is None:
        return {
            "registry_loaded": report["registry_loaded"],
            "tables": [{"name": t["name"], "physical": t["physical"], "status": t["status"]} for t in tables],
        }
    name = _table_name(graph, str(table))
    entry = next(t for t in tables if t["name"] == name)
    return {"registry_loaded": report["registry_loaded"], **entry}


def offline_tools(project: Path | str, description: Path | str | None = None) -> tuple[Tool, ...]:
    """Return the tools that read only the project files under ``project``, or the ``description`` when given."""
    root = Path(project)
    source = None if description is None else Path(description)
    return (
        Tool(
            "graph_lookup",
            "Read the project's task dependency graph: one task's node, upstream and downstream tasks and reads, or "
            "every task with the run order and diagnostics when no task is given. Offline; task modules are never run.",
            {"task": {"type": "string", "description": "task id (catalog.schema.name); omit to list every task"}},
            lambda a: graph_lookup(root, a, source),
        ),
        Tool(
            "lineage_lookup",
            "Find the tasks that write and read one table, and the tables upstream and downstream of it. Offline.",
            {"table": {"type": "string", "description": "logical (catalog.schema.name) or physical table name"}},
            lambda a: lineage_lookup(root, a, source),
            required=("table",),
        ),
        Tool(
            "catalog_lookup",
            "Read one table's catalog entry (description, grain, columns with types and sensitivity from the column "
            "registry, producers), or list every table with its documentation status. Offline.",
            {
                "table": {"type": "string", "description": "logical or physical table name; omit to list tables"},
                "registry": {
                    "type": "string",
                    "description": "registry file relative to the project (default: the project's [registry] file)",
                },
            },
            lambda a: catalog_lookup(root, a, source),
        ),
    )


__all__ = ["ArgumentError", "Tool", "catalog_lookup", "graph_lookup", "lineage_lookup", "offline_tools"]
