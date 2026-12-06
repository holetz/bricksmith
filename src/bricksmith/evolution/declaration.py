"""Declaration files (JSON or TOML): the desired schema plus optional evolution and maintenance sections."""

from __future__ import annotations

import json
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from bricksmith.evolution.errors import SchemaSpecError
from bricksmith.evolution.maintenance import MaintenanceSpec, parse_maintenance
from bricksmith.evolution.model import TableSchema
from bricksmith.evolution.planner import EvolutionPolicy, parse_policy

if TYPE_CHECKING:
    from collections.abc import Mapping

    from bricksmith.graph.model import TaskGraph
    from bricksmith.registry.model import Registry

_TABLE_KEYS = ("comment", "checks", "primary_key", "foreign_keys", "properties", "evolution", "maintenance")


@dataclass(frozen=True)
class Declaration:
    """A parsed declaration file."""

    schema: TableSchema
    policy: EvolutionPolicy = field(default_factory=EvolutionPolicy)
    maintenance: MaintenanceSpec = field(default_factory=MaintenanceSpec)


def parse_declaration(data: dict[str, Any]) -> Declaration:
    """Validate a declaration mapping."""
    body = dict(data)
    policy = parse_policy(body.pop("evolution", None))
    maintenance = parse_maintenance(body.pop("maintenance", None))
    return Declaration(TableSchema.from_dict(body), policy, maintenance)


def _read(path: Path | str) -> dict[str, Any]:
    file = Path(path)
    try:
        text = file.read_text(encoding="utf-8")
        return tomllib.loads(text) if file.suffix == ".toml" else json.loads(text)
    except (OSError, ValueError) as error:
        msg = f"cannot read {file.name}: {error}"
        raise SchemaSpecError(msg) from error


def load_declaration(path: Path | str) -> Declaration:
    """Load a ``.toml`` or ``.json`` declaration file."""
    return parse_declaration(_read(path))


def load_live_snapshot(path: Path | str) -> TableSchema:
    """Load a live-state snapshot (``TableSchema.to_dict`` output) so diff and plan run with no workspace."""
    return TableSchema.from_dict(_read(path))


def declaration_from_options(options: Mapping[str, object], registry: Registry | None = None) -> Declaration:
    """Return the declaration a ``Table`` task's write options carry: its schema, description and policies.

    Column tags are governance, not schema; an ``scd2`` table adds its generated history columns. A column that
    references the registry takes its type from ``registry``; without one it cannot be planned and is refused.
    """
    columns = options.get("schema")
    if not isinstance(columns, list) or not columns:
        msg = "the task declares no schema; only a Table task carries a declared table schema"
        raise SchemaSpecError(msg)
    body: dict[str, Any] = {key: options[key] for key in _TABLE_KEYS if key in options}
    if registry is not None:
        from bricksmith.registry.references import resolve_schema  # noqa: PLC0415 - keep the import light

        columns, _ = resolve_schema(columns, registry)
    untyped = [str(c["name"]) for c in columns if not c.get("type")]
    if untyped:
        msg = f"columns {untyped} reference the registry and have no type; pass the registry to resolve them"
        raise SchemaSpecError(msg)
    body["columns"] = [{k: v for k, v in column.items() if k not in ("tags", "registry")} for column in columns]
    if options.get("write") == "scd2":
        effective = next(c["type"] for c in body["columns"] if c["name"] == options["effective"])
        body["columns"] += [
            {"name": options["valid_from"], "type": effective},
            {"name": options["valid_to"], "type": effective},
            {"name": options["current"], "type": "boolean"},
        ]
    return parse_declaration(body)


def task_declaration(graph: TaskGraph, task_id: str) -> tuple[str, Declaration]:
    """Return the physical table a ``Table`` task writes and the declaration its attributes make.

    Foreign keys reference the physical tables the graph resolves for them.
    """
    node = graph.task(task_id)
    physical = {output.name: output.physical for output in graph.outputs}
    options = dict(node.metadata)
    if "foreign_keys" in options:
        options["foreign_keys"] = graph.foreign_keys(task_id)
    try:
        declaration = declaration_from_options(options)
    except SchemaSpecError as error:
        msg = f"{task_id}: {error.message}"
        raise SchemaSpecError(msg) from error
    return physical[node.outputs[0]], declaration
