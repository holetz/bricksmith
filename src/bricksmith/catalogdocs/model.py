"""Join the task graph with the optional column registry into a plain, sorted report."""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from bricksmith.registry.metadata import sensitivity_coverage

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

    from bricksmith.graph.model import TaskGraph
    from bricksmith.registry.model import Registry
    from bricksmith.storage.provenance import WriteProvenance

CATALOG_VERSION = 1
DOCUMENTED = "documented"
INCOMPLETE = "incomplete"
#: Edge kinds that carry data from a table to the task reading it; ``external`` and ``after`` do not.
_DATA_KINDS = frozenset({"data", "temporal"})


@dataclass(frozen=True)
class TableDetail:
    """Storage metadata of one table, read from its metadata only (never from its data)."""

    size_bytes: int
    num_files: int
    partition_columns: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, object]:
        """Return the serializable form."""
        return {
            "num_files": self.num_files,
            "partition_columns": list(self.partition_columns),
            "size_bytes": self.size_bytes,
        }


@dataclass(frozen=True)
class SourceDoc:
    """Where a producing task is declared: its id, project-relative file and line."""

    task: str
    path: str
    line: int


@dataclass(frozen=True)
class ExternalRead:
    """A resource outside the project read by ``task``, found statically."""

    resource: str
    task: str


@dataclass(frozen=True)
class ColumnDoc:
    """One registry column as resolved for a table."""

    name: str
    type: str
    description: str
    sensitivity: str
    code: SourceDoc | None = None


@dataclass(frozen=True)
class TableDoc:
    """One logical output, its physical name, producers and registry metadata."""

    name: str
    physical: str
    scope: str
    producers: tuple[str, ...]
    status: str
    description: str = ""
    grain: tuple[str, ...] = ()
    columns: tuple[ColumnDoc, ...] = ()
    last_write: WriteProvenance | None = None
    sources: tuple[SourceDoc, ...] = ()
    upstream: tuple[str, ...] = ()
    external: tuple[ExternalRead, ...] = ()
    downstream: tuple[str, ...] = ()
    detail: TableDetail | None = None


@dataclass(frozen=True)
class ModelDoc:
    """A model named by a ``Train``, ``Evaluate`` or ``Predict`` task's ``model`` and its tasks as (id, role, alias)."""

    name: str
    tasks: tuple[tuple[str, str, str], ...]


@dataclass(frozen=True)
class LineageDoc:
    """One read: who consumed what, from which producer."""

    consumer: str
    target: str
    producer: str
    kind: str
    provenance: str


@dataclass(frozen=True)
class CatalogReport:
    """The whole catalog; every collection is sorted and nothing is time dependent."""

    tables: tuple[TableDoc, ...]
    models: tuple[ModelDoc, ...]
    lineage: tuple[LineageDoc, ...]
    registry_loaded: bool
    registry_only: tuple[str, ...]
    classified: tuple[str, ...]
    unclassified: tuple[str, ...]
    unknown: tuple[str, ...]
    diagnostics: tuple[tuple[str, str, str, str], ...]
    revision: str = ""

    @property
    def incomplete(self) -> tuple[str, ...]:
        """Return the tables lacking registry metadata."""
        return tuple(t.name for t in self.tables if t.status == INCOMPLETE)


def _models(graph: TaskGraph) -> tuple[ModelDoc, ...]:
    found: dict[str, set[tuple[str, str, str]]] = {}
    for node in graph.tasks:
        declared = node.metadata.get("model_task")
        if not isinstance(declared, dict) or not isinstance(declared.get("model"), str):
            continue
        entry = (node.id, str(declared.get("role", "")), str(declared.get("alias", "")))
        found.setdefault(declared["model"], set()).add(entry)
    return tuple(ModelDoc(name, tuple(sorted(found[name]))) for name in sorted(found))


def _table(name: str, physical: str, producers: tuple[str, ...], registry: Registry | None) -> TableDoc:
    scope = name.rpartition(".")[0]
    key = next((k for k in (name, physical) if registry is not None and k in registry.tables), None)
    if registry is None or key is None:
        return TableDoc(name, physical, scope, tuple(sorted(producers)), INCOMPLETE)
    spec = registry.tables[key]
    columns = []
    for col in sorted(spec.columns):
        resolved = registry.resolve(key, col)
        if resolved is not None:
            columns.append(ColumnDoc(col, resolved.type, resolved.description, resolved.sensitivity))
    return TableDoc(
        name, physical, scope, tuple(sorted(producers)), DOCUMENTED, spec.description, spec.grain, tuple(columns)
    )


def _connections(graph: TaskGraph, table: TableDoc) -> TableDoc:
    """Attach the producers' sources, upstream tables and external reads, and the table's downstream consumers."""
    producers = set(table.producers)
    nodes = {node.id: node for node in graph.tasks if node.id in producers}
    sources = tuple(sorted((SourceDoc(n.id, n.path, n.line) for n in nodes.values() if n.path), key=lambda s: s.task))
    upstream: set[str] = set()
    external: set[ExternalRead] = set()
    downstream: set[str] = set()
    for edge in graph.edges:
        if edge.consumer in producers:
            if edge.kind in _DATA_KINDS and edge.target and edge.target != table.name:
                upstream.add(edge.target)
            elif edge.kind == "external":
                external.add(ExternalRead(edge.target or edge.reference, edge.consumer))
        elif edge.kind in _DATA_KINDS and edge.target == table.name:
            downstream.add(edge.consumer)
    return replace(
        table,
        sources=sources,
        upstream=tuple(sorted(upstream)),
        external=tuple(sorted(external, key=lambda x: (x.resource, x.task))),
        downstream=tuple(sorted(downstream)),
    )


def _pointer(root: Path, sources: tuple[SourceDoc, ...], column: str) -> SourceDoc | None:
    """Return where ``column`` is produced: the first producer line naming it, else the first producer's declaration."""
    word = re.compile(rf"(?<![\w]){re.escape(column)}(?![\w])")
    for source in sources:
        try:
            lines = (root / source.path).read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeDecodeError):
            continue
        for number, text in enumerate(lines, start=1):
            if word.search(text):
                return SourceDoc(source.task, source.path, number)
    return sources[0] if sources else None


def _pointers(table: TableDoc, root: Path) -> TableDoc:
    """Give every column of ``table`` a code pointer; the producing files are read as text, never imported."""
    columns = tuple(replace(c, code=_pointer(root, table.sources, c.name)) for c in table.columns)
    return replace(table, columns=columns)


def build_catalog(  # noqa: PLR0913 - one optional layer per argument
    graph: TaskGraph,
    registry: Registry | None = None,
    provenance: Mapping[str, WriteProvenance] | None = None,
    details: Mapping[str, TableDetail] | None = None,
    *,
    project_root: Path | None = None,
    revision: str = "",
) -> CatalogReport:
    """Build the report from the graph and, when given, the registry, last-write provenance and detail by physical name.

    Nothing here reads data; ``provenance`` and ``details`` are whatever the caller already read. With
    ``project_root`` the producing source files are read as text to point each column at its code; ``revision``
    is stamped on the report as given.
    """
    tables = tuple(
        sorted(
            (_connections(graph, _table(o.name, o.physical, o.producers, registry)) for o in graph.outputs), key=_name
        )
    )
    if project_root is not None:
        tables = tuple(_pointers(t, project_root) for t in tables)
    if provenance:
        tables = tuple(replace(t, last_write=provenance.get(t.physical)) for t in tables)
    if details:
        tables = tuple(replace(t, detail=details.get(t.physical)) for t in tables)
    keys = {k for t in tables if t.status == DOCUMENTED for k in (t.name, t.physical)}
    coverage = None
    if registry is not None:
        coverage = sensitivity_coverage(registry, sorted(keys & set(registry.tables)))
    lineage = tuple(
        sorted(
            (
                LineageDoc(e.consumer, e.target or e.reference, e.producer or "", e.kind, e.provenance)
                for e in graph.edges
            ),
            key=lambda x: (x.consumer, x.target, x.producer, x.kind, x.provenance),
        )
    )
    only = tuple(sorted(set(registry.tables) - keys)) if registry is not None else ()
    return CatalogReport(
        tables=tables,
        models=_models(graph),
        lineage=lineage,
        registry_loaded=registry is not None,
        registry_only=only,
        classified=coverage.classified if coverage else (),
        unclassified=coverage.unclassified if coverage else (),
        unknown=coverage.unknown if coverage else (),
        diagnostics=tuple(sorted((d.severity, d.code, d.subject, d.message) for d in graph.diagnostics)),
        revision=revision,
    )


def _name(table: TableDoc) -> str:
    return table.name
