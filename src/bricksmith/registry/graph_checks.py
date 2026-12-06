"""Check the declared outputs and columns of a task graph against the registry and the naming rules."""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

from bricksmith.registry.overrides import (
    REMOVE,
    classify_mismatch,
    find_override,
    mismatch_message,
    normal,
    same_type,
)
from bricksmith.registry.references import reference_of

if TYPE_CHECKING:
    from collections.abc import Mapping

    from bricksmith.graph.model import TaskGraph
    from bricksmith.registry.checks import _Add
    from bricksmith.registry.model import Registry
    from bricksmith.registry.preset import Preset


def _registered_name(graph: TaskGraph, registry: Registry, logical: str) -> str:
    """Return the registry key of a graph output (logical, then physical name), or ``""``."""
    if logical in registry.tables:
        return logical
    physical = next((o.physical for o in graph.outputs if o.name == logical), "")
    return physical if physical in registry.tables else ""


def _check_names(graph: TaskGraph, columns: set[str], preset: Preset, add: _Add) -> None:
    from bricksmith.registry.checks import check_name, tokens  # noqa: PLC0415 - checks imports this module lazily

    seen: set[tuple[str, str]] = set()
    for output in graph.outputs:
        catalog, schema, table = output.name.split(".")
        for scope, name in (("catalog", catalog), ("schema", schema), ("table", table)):
            if (scope, name) in seen:
                continue
            seen.add((scope, name))
            for rule, message in check_name(scope, name, preset.scopes[scope], preset.vocabulary):
                add(rule, f"{scope}:{name}", message, output.name)
        repeated = sorted((set(tokens(catalog)) | set(tokens(schema))) & set(tokens(table)))
        if repeated:
            message = f"table name '{table}' repeats the catalog or schema words {repeated}"
            add("naming.redundant_word", output.name, message, output.name)
    for column in sorted(columns):
        for rule, message in check_name("column", column, preset.scopes["column"], preset.vocabulary):
            add(rule, f"column:{column}", message, "graph")


def _mismatch_findings(mismatches: list[tuple[str, str, str, str, str]], add: _Add) -> None:
    """Record ``registry.type_mismatch`` for every undeclared override, classified across the whole graph."""
    tables_by_change: dict[tuple[str, str], set[str]] = {}
    for _, table, column, declared, _registered in mismatches:
        tables_by_change.setdefault((column, normal(declared)), set()).add(table)
    for subject, table, column, declared, registered in mismatches:
        tables = tables_by_change[(column, normal(declared))]
        kind = classify_mismatch(tables)
        add("registry.type_mismatch", subject, mismatch_message(column, declared, registered, kind, tables), table)


def _unused_overrides(registry: Registry, used: set[tuple[str, str]], add: _Add) -> None:
    for override in registry.overrides:
        if (override.table, override.column) not in used:
            subject = f"{override.table}.{override.column}"
            message = f"override for '{subject}' is not used by any task in the graph; {REMOVE} it"
            add("override.unused", subject, message, "overrides")


def graph_findings(graph: TaskGraph, registry: Registry, preset: Preset, add: _Add) -> None:  # noqa: C901, PLR0912
    """Record the naming, registry-type and consistency findings of ``graph``; reads nothing but the graph."""
    for diagnostic in graph.errors:
        add(
            "graph.invalid",
            f"{diagnostic.code}:{diagnostic.subject}",
            f"the task graph has an error ({diagnostic.code}): {diagnostic.message}",
            diagnostic.path or "graph",
        )
    columns: set[str] = set()
    types: dict[str, dict[str, set[str]]] = {}
    used: set[tuple[str, str]] = set()
    mismatches: list[tuple[str, str, str, str, str]] = []  # subject, table, column, declared, registered
    for node in graph.tasks:
        schema = node.metadata.get("schema")
        if not isinstance(schema, list) or not node.outputs:
            continue
        table = node.outputs[0]
        key = _registered_name(graph, registry, table)
        for entry in cast("list[Mapping[str, object]]", schema):
            column = str(entry["name"])
            columns.add(column)
            subject = f"{table}.{column}"
            declared = str(entry.get("type") or "")
            reference = reference_of(entry)
            registered = (
                registry.resolve(key, reference or column) if key else registry.columns.get(reference or column)
            )
            if reference is not None and (registered is None or not registered.type):
                message = f"column '{column}' references registry column '{reference}', which is not defined"
                add("registry.reference_unknown", subject, message, table)
            elif reference is None and registered is None:
                add("registry.column_unregistered", subject, f"column '{column}' is not in the registry", table)
            elif registered is not None and registered.type:
                if declared and not same_type(declared, registered.type):
                    override = find_override(registry, key, column, declared) if key else None
                    if override is not None:
                        used.add((override.table, override.column))
                    else:
                        mismatches.append((subject, table, column, declared, registered.type))
                declared = declared or registered.type
            if declared:
                types.setdefault(column, {}).setdefault(normal(declared), set()).add(table)
    _mismatch_findings(mismatches, add)
    _unused_overrides(registry, used, add)
    for column, by_type in sorted(types.items()):
        if len(by_type) > 1:
            found = "; ".join(f"{kind} in {', '.join(sorted(tables))}" for kind, tables in sorted(by_type.items()))
            add(
                "registry.type_conflict",
                column,
                f"column '{column}' has different types across tables: {found}",
                "graph",
            )
    _check_names(graph, columns, preset, add)
