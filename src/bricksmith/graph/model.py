"""The retained dependency graph: plain, serializable records with stable ordering."""

from __future__ import annotations

import heapq
import json
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, cast

from bricksmith.errors import ValidationError
from bricksmith.tasks.declaration import DATA, VariantValue
from bricksmith.tasks.diagnostics import ERROR, Diagnostic

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence
    from pathlib import Path

GRAPH_VERSION = 1
#: The edge kind of an ``after`` entry: it orders the consumer after ``producer`` and carries no data.
AFTER = "after"


@dataclass(frozen=True)
class TaskNode:
    """One runnable task: a task class expanded for one parameter variant.

    ``id`` is ``catalog.schema.name`` plus ``[param=value,...]`` for a variant. ``outputs`` are
    qualified logical names; physical names live on :class:`Output`. ``kind`` is derived from the
    nearest built-in base and ``cls`` is the class name in ``path``. ``metadata`` holds the options
    the base translated from its own typed attributes.
    """

    id: str
    catalog: str
    schema: str
    name: str
    kind: str
    cls: str
    path: str
    line: int
    outputs: tuple[str, ...] = ()
    variant: Mapping[str, VariantValue] = field(default_factory=dict)
    enabled: bool = True
    static: bool = False
    after: tuple[str, ...] = ()
    ops: Mapping[str, object] = field(default_factory=dict)
    external_sinks: tuple[str, ...] = ()
    protected: bool = False
    operations: tuple[str, ...] = ()
    slice_mode: str = ""
    metadata: Mapping[str, object] = field(default_factory=dict)

    @property
    def scope(self) -> str:
        """Return the logical scope, ``catalog.schema``."""
        return f"{self.catalog}.{self.schema}"

    def to_dict(self) -> dict[str, object]:
        """Return the serializable form."""
        extra: dict[str, object] = {"slice_mode": self.slice_mode} if self.slice_mode else {}
        return {
            **extra,
            "after": list(self.after),
            "catalog": self.catalog,
            "cls": self.cls,
            "enabled": self.enabled,
            "external_sinks": list(self.external_sinks),
            "id": self.id,
            "kind": self.kind,
            "line": self.line,
            "metadata": dict(self.metadata),
            "name": self.name,
            "operations": list(self.operations),
            "ops": dict(self.ops),
            "outputs": list(self.outputs),
            "path": self.path,
            "protected": self.protected,
            "schema": self.schema,
            "static": self.static,
            "variant": dict(self.variant),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> TaskNode:
        """Rebuild a node from :meth:`to_dict` output."""
        return cls(
            id=data["id"],
            catalog=data["catalog"],
            schema=data["schema"],
            name=data["name"],
            kind=data["kind"],
            cls=data["cls"],
            path=data["path"],
            line=int(data["line"]),
            outputs=tuple(data["outputs"]),
            variant=dict(data["variant"]),
            enabled=bool(data["enabled"]),
            static=bool(data["static"]),
            after=tuple(data["after"]),
            ops=dict(data["ops"]),
            external_sinks=tuple(data["external_sinks"]),
            protected=bool(data["protected"]),
            operations=tuple(data["operations"]),
            slice_mode=str(data.get("slice_mode", "")),
            metadata=dict(data["metadata"]),
        )


@dataclass(frozen=True)
class Output:
    """A logical output, the physical name the mapping gives it, and the tasks that produce it."""

    name: str
    physical: str
    producers: tuple[str, ...]

    def to_dict(self) -> dict[str, object]:
        """Return the serializable form."""
        return {"name": self.name, "physical": self.physical, "producers": list(self.producers)}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Output:
        """Rebuild an output from :meth:`to_dict` output."""
        return cls(name=data["name"], physical=data["physical"], producers=tuple(data["producers"]))


@dataclass(frozen=True)
class ReadLevel:
    """One level a read may fall back to: a deploy target and the physical name it gives each logical output."""

    name: str
    physical: Mapping[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, object]:
        """Return the serializable form."""
        return {"name": self.name, "physical": dict(sorted(self.physical.items()))}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> ReadLevel:
        """Rebuild a level from :meth:`to_dict` output."""
        return cls(name=data["name"], physical=dict(data["physical"]))


@dataclass(frozen=True)
class Edge:
    """One read of ``consumer``.

    ``kind`` is ``data``, ``external``, ``temporal`` or ``after``; ``provenance`` is ``declared`` or
    ``inferred``. ``target`` is the resolved logical name (or the external resource) and
    ``producer`` the task that owns it; both are ``None`` when the reference did not resolve. An
    ``after`` edge orders only: its ``reference`` is the ``after`` entry, ``target`` is ``None`` and
    ``producer`` the task it follows.
    """

    consumer: str
    reference: str
    kind: str
    provenance: str
    target: str | None
    producer: str | None
    path: str
    line: int

    def sort_key(self) -> tuple[str, str, str, str, str, str, int]:
        """Return a total ordering key that tolerates unresolved edges."""
        return (self.consumer, self.target or "", self.producer or "", self.kind, self.provenance, self.path, self.line)

    def to_dict(self) -> dict[str, object]:
        """Return the serializable form."""
        return {
            "consumer": self.consumer,
            "kind": self.kind,
            "line": self.line,
            "path": self.path,
            "producer": self.producer,
            "provenance": self.provenance,
            "reference": self.reference,
            "target": self.target,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Edge:
        """Rebuild an edge from :meth:`to_dict` output."""
        return cls(
            consumer=data["consumer"],
            reference=data["reference"],
            kind=data["kind"],
            provenance=data["provenance"],
            target=data["target"],
            producer=data["producer"],
            path=data["path"],
            line=int(data["line"]),
        )


def _names(value: object) -> tuple[str, ...]:
    if isinstance(value, str):
        return (value,)
    if isinstance(value, list | tuple):
        return tuple(str(item) for item in cast("Sequence[object]", value))
    return ()


def resolve_foreign_keys(
    node: TaskNode, edges: Iterable[Edge], nodes: Mapping[str, TaskNode], physical: Mapping[str, str]
) -> tuple[dict[str, dict[str, object]], list[tuple[str, str]]]:
    """Return ``node``'s foreign keys with physical references and referenced columns, plus ``(name, problem)`` pairs.

    A reference is bound like a read (the node's data edge for it); its ``ref_columns`` default to the
    producer's ``primary_key`` and must equal it. A reference with no producer is left out: the graph
    already reports it as ``missing_producer``.
    """
    raw = node.metadata.get("foreign_keys")
    if not isinstance(raw, dict):
        return {}, []
    bound = {e.reference: e for e in edges if e.consumer == node.id and e.kind == DATA}
    resolved: dict[str, dict[str, object]] = {}
    problems: list[tuple[str, str]] = []
    for name, entry in sorted(cast("dict[str, object]", raw).items()):
        if not isinstance(entry, dict):
            continue
        fields = cast("dict[str, object]", entry)
        edge = bound.get(str(fields.get("references")))
        producer = nodes.get(edge.producer or "") if edge else None
        if edge is None or edge.target is None or producer is None:
            continue
        key = _names(producer.metadata.get("primary_key"))
        columns = _names(fields.get("columns"))
        wanted = _names(fields.get("ref_columns")) or key
        if not key:
            problems.append((name, f"{edge.target} declares no primary_key to reference"))
        elif wanted != key:
            problems.append((name, f"ref_columns {list(wanted)} are not the primary key {list(key)} of {edge.target}"))
        elif len(columns) != len(key):
            problems.append(
                (name, f"{len(columns)} column(s) cannot reference the {len(key)}-column key of {edge.target}")
            )
        else:
            resolved[name] = {"columns": list(columns), "references": physical[edge.target], "ref_columns": list(key)}
    return resolved, problems


@dataclass(frozen=True)
class TaskGraph:
    """The complete graph: every task, output, read and diagnostic, valid or not."""

    tasks: tuple[TaskNode, ...] = ()
    outputs: tuple[Output, ...] = ()
    edges: tuple[Edge, ...] = ()
    diagnostics: tuple[Diagnostic, ...] = ()
    root: Path | None = field(default=None, compare=False)  # the project root the graph was built for, when known
    #: The active target first, then its ``read_fallback`` targets; empty when the target declares no fallback.
    read_levels: tuple[ReadLevel, ...] = ()

    @property
    def errors(self) -> tuple[Diagnostic, ...]:
        """Return the diagnostics that make the graph invalid."""
        return tuple(item for item in self.diagnostics if item.severity == ERROR)

    @property
    def ok(self) -> bool:
        """Tell whether the graph has no error."""
        return not self.errors

    def task(self, task_id: str) -> TaskNode:
        """Return the task with this identity."""
        for node in self.tasks:
            if node.id == task_id:
                return node
        msg = f"no task {task_id!r} in the graph"
        raise ValidationError(msg)

    def foreign_keys(self, task_id: str) -> dict[str, dict[str, object]]:
        """Return the task's foreign keys resolved to physical tables and referenced key columns."""
        nodes = {node.id: node for node in self.tasks}
        physical = {output.name: output.physical for output in self.outputs}
        return resolve_foreign_keys(self.task(task_id), self.edges, nodes, physical)[0]

    def dependencies(self, task_id: str, *, kind: str = DATA) -> tuple[str, ...]:
        """Return the producers ``task_id`` reads through edges of ``kind``, sorted."""
        found = {e.producer for e in self.edges if e.consumer == task_id and e.kind == kind and e.producer}
        return tuple(sorted(found))

    def predecessors(self, task_id: str) -> tuple[str, ...]:
        """Return the tasks ``task_id`` runs after: the producers it reads and its ``after`` tasks, sorted."""
        return tuple(sorted({*self.dependencies(task_id), *self.dependencies(task_id, kind=AFTER)}))

    def order(self) -> tuple[str, ...]:
        """Return task identities in a deterministic topological order over ``data`` and ``after`` edges.

        Temporal edges read an earlier window or version, so they never constrain the order.
        """
        waiting = {node.id: set(self.predecessors(node.id)) for node in self.tasks}
        ready = [task_id for task_id, needs in waiting.items() if not needs]
        heapq.heapify(ready)
        ordered: list[str] = []
        while ready:
            current = heapq.heappop(ready)
            ordered.append(current)
            del waiting[current]
            for task_id, needs in waiting.items():
                if current in needs:
                    needs.discard(current)
                    if not needs:
                        heapq.heappush(ready, task_id)
        if waiting:
            msg = f"the graph has a dependency cycle among: {', '.join(sorted(waiting))}"
            raise ValidationError(msg)
        return tuple(ordered)

    def to_dict(self) -> dict[str, object]:
        """Return the serializable form; lists are already in stable order and ``read_levels`` appear only when set."""
        levels = {"read_levels": [item.to_dict() for item in self.read_levels]} if self.read_levels else {}
        return {
            **levels,
            "diagnostics": [item.to_dict() for item in self.diagnostics],
            "edges": [item.to_dict() for item in self.edges],
            "outputs": [item.to_dict() for item in self.outputs],
            "tasks": [item.to_dict() for item in self.tasks],
            "version": GRAPH_VERSION,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> TaskGraph:
        """Rebuild a graph from :meth:`to_dict` output."""
        if data.get("version") != GRAPH_VERSION:
            msg = f"unsupported graph version {data.get('version')!r}; expected {GRAPH_VERSION}"
            raise ValidationError(msg)
        return cls(
            tasks=tuple(TaskNode.from_dict(item) for item in data["tasks"]),
            outputs=tuple(Output.from_dict(item) for item in data["outputs"]),
            edges=tuple(Edge.from_dict(item) for item in data["edges"]),
            diagnostics=tuple(Diagnostic.from_dict(item) for item in data["diagnostics"]),
            read_levels=tuple(ReadLevel.from_dict(item) for item in data.get("read_levels", ())),
        )

    def to_json(self) -> str:
        """Return sorted, indented JSON that is identical for identical graphs."""
        return json.dumps(self.to_dict(), indent=2, sort_keys=True) + "\n"

    @classmethod
    def from_json(cls, text: str) -> TaskGraph:
        """Rebuild a graph from :meth:`to_json` output."""
        return cls.from_dict(json.loads(text))
