"""The neutral project description: tasks, outputs, edges and jobs any engine can emit.

A description is plain JSON with a format name and a version, so a project built on another task engine can
describe itself to bricksmith's read-only tools without bricksmith's task classes::

    {"format": "bricksmith.project-description", "version": 2,
     "tasks": [{"id": "sales.clean", "name": "clean", "kind": "table", "outputs": ["sales.clean"],
                "enabled": true, "scope": "sales", "duration_seconds": 42.0,
                 "history": [41.0, 43.5]}],
     "outputs": [{"name": "sales.clean", "physical": "dev.sales.clean", "producers": ["sales.clean"],
                  "columns": [{"name": "id", "type": "bigint"}]}],
     "edges": [{"consumer": "sales.report", "producer": "sales.clean", "target": "sales.clean",
                "reference": "clean", "kind": "data", "origin": "declared"}],
     "jobs": [{"key": "nightly", "name": "nightly", "tasks": ["sales.clean", "sales.report"]}]}

The loader is strict: an unknown format, an unsupported version or an unknown key is refused, and every
cross-reference must resolve. A change to the meaning or the required fields bumps :data:`DESCRIPTION_VERSION`;
version 2 added the optional per-task ``history``, ``path`` and ``line``, and version 1 documents still load.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from bricksmith.errors import ValidationError

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

#: The format name every description carries.
FORMAT = "bricksmith.project-description"
#: The version :meth:`ProjectDescription.to_dict` writes.
DESCRIPTION_VERSION = 2
#: Every version :func:`parse_description` reads.
SUPPORTED_VERSIONS: tuple[int, ...] = (1, 2)
#: The first version whose tasks may carry ``history``, ``path`` and ``line``.
HISTORY_SINCE = 2
#: Edge kinds: a data read, an external input, a read of an earlier window or version, an ordering only.
EDGE_KINDS = ("data", "external", "temporal", "after")
#: Where an edge came from: written by the author, or inferred from code or SQL.
ORIGINS = ("declared", "inferred")


def _fail(message: str) -> ValidationError:
    return ValidationError(f"project description: {message}")


def _object(value: object, where: str, required: Sequence[str], optional: Sequence[str] = ()) -> dict[str, Any]:
    if not isinstance(value, dict):
        msg = f"{where} must be an object"
        raise _fail(msg)
    data = cast("dict[str, Any]", value)
    missing = [key for key in required if key not in data]
    if missing:
        msg = f"{where} lacks {', '.join(missing)}"
        raise _fail(msg)
    unknown = sorted(set(data) - {*required, *optional})
    if unknown:
        msg = f"{where} has unknown key(s) {', '.join(unknown)}"
        raise _fail(msg)
    return data


def _text(value: object, where: str, *, empty: bool = False) -> str:
    if not isinstance(value, str) or (not empty and not value):
        msg = f"{where} must be {'a' if empty else 'a non-empty'} string"
        raise _fail(msg)
    return value


def _optional_text(value: object, where: str) -> str | None:
    return None if value is None else _text(value, where)


def _texts(value: object, where: str) -> tuple[str, ...]:
    if not isinstance(value, list):
        msg = f"{where} must be a list of strings"
        raise _fail(msg)
    return tuple(_text(item, f"{where}[{index}]") for index, item in enumerate(cast("list[object]", value)))


def _list(value: object, where: str) -> list[object]:
    if not isinstance(value, list):
        msg = f"{where} must be a list"
        raise _fail(msg)
    return cast("list[object]", value)


def _choice(value: object, where: str, choices: Sequence[str]) -> str:
    if value not in choices:
        msg = f"{where} must be one of {', '.join(choices)}, got {value!r}"
        raise _fail(msg)
    return cast("str", value)


def _seconds_list(value: object, where: str) -> tuple[float, ...]:
    items = _list(value, where)
    seconds: list[float] = []
    for index, item in enumerate(items):
        if isinstance(item, bool) or not isinstance(item, int | float) or item < 0:
            msg = f"{where}[{index}] must be a number of seconds, zero or more"
            raise _fail(msg)
        seconds.append(float(item))
    return tuple(seconds)


@dataclass(frozen=True)
class Column:
    """One declared column of an output; ``type`` is empty when the source declares none."""

    name: str
    type: str = ""
    comment: str = ""

    def to_dict(self) -> dict[str, object]:
        """Return the serializable form; an empty comment is left out."""
        return {"name": self.name, "type": self.type, **({"comment": self.comment} if self.comment else {})}

    @classmethod
    def from_dict(cls, value: object, where: str = "column") -> Column:
        """Validate and rebuild a column."""
        data = _object(value, where, ("name", "type"), ("comment",))
        comment = data.get("comment", "")
        return cls(
            name=_text(data["name"], f"{where}.name"),
            type=_text(data["type"], f"{where}.type", empty=True),
            comment=_text(comment, f"{where}.comment", empty=True),
        )


@dataclass(frozen=True)
class DescribedTask:
    """One runnable task: identity, outputs, optional source ``path`` and ``line``, duration and run history.

    ``path`` (project-relative) and ``line`` locate the task's source; ``history`` holds the seconds of the task's
    successful runs, most recent first. All three are keys of version 2 and later.
    """

    id: str
    name: str
    kind: str
    outputs: tuple[str, ...] = ()
    enabled: bool = True
    scope: str | None = None
    duration_seconds: float | None = None
    path: str | None = None
    line: int | None = None
    history: tuple[float, ...] = ()

    def to_dict(self) -> dict[str, object]:
        """Return the serializable form; ``path`` and ``line`` are left out when the source does not say."""
        source: dict[str, object] = {}
        if self.path is not None:
            source["path"] = self.path
            if self.line is not None:
                source["line"] = self.line
        return {
            **source,
            "duration_seconds": self.duration_seconds,
            "enabled": self.enabled,
            "history": list(self.history),
            "id": self.id,
            "kind": self.kind,
            "name": self.name,
            "outputs": list(self.outputs),
            "scope": self.scope,
        }

    @classmethod
    def from_dict(cls, value: object, where: str = "task", version: int = DESCRIPTION_VERSION) -> DescribedTask:
        """Validate and rebuild a task; ``history``, ``path`` and ``line`` are keys of version 2 and later only."""
        later = ("history", "path", "line") if version >= HISTORY_SINCE else ()
        optional = ("enabled", "scope", "duration_seconds", *later)
        data = _object(value, where, ("id", "name", "kind", "outputs"), optional)
        enabled = data.get("enabled", True)
        if not isinstance(enabled, bool):
            msg = f"{where}.enabled must be true or false"
            raise _fail(msg)
        duration = data.get("duration_seconds")
        number = isinstance(duration, int | float) and not isinstance(duration, bool)
        if duration is not None and (not number or duration < 0):
            msg = f"{where}.duration_seconds must be a number of seconds, zero or more, or null"
            raise _fail(msg)
        line = data.get("line")
        if line is not None and (isinstance(line, bool) or not isinstance(line, int) or line < 1):
            msg = f"{where}.line must be a whole number, one or more, or null"
            raise _fail(msg)
        path = _optional_text(data.get("path"), f"{where}.path")
        if line is not None and path is None:
            msg = f"{where}.line needs {where}.path"
            raise _fail(msg)
        return cls(
            id=_text(data["id"], f"{where}.id"),
            name=_text(data["name"], f"{where}.name"),
            kind=_text(data["kind"], f"{where}.kind"),
            outputs=_texts(data["outputs"], f"{where}.outputs"),
            enabled=enabled,
            scope=_optional_text(data.get("scope"), f"{where}.scope"),
            duration_seconds=None if duration is None else float(duration),
            path=path,
            line=line,
            history=_seconds_list(data.get("history", []), f"{where}.history"),
        )


@dataclass(frozen=True)
class DescribedOutput:
    """A logical output, the physical object it maps to, the tasks that produce it and its declared columns."""

    name: str
    physical: str
    producers: tuple[str, ...]
    columns: tuple[Column, ...] = ()

    def to_dict(self) -> dict[str, object]:
        """Return the serializable form."""
        return {
            "columns": [column.to_dict() for column in self.columns],
            "name": self.name,
            "physical": self.physical,
            "producers": list(self.producers),
        }

    @classmethod
    def from_dict(cls, value: object, where: str = "output") -> DescribedOutput:
        """Validate and rebuild an output."""
        data = _object(value, where, ("name", "physical", "producers"), ("columns",))
        columns = _list(data.get("columns", []), f"{where}.columns")
        return cls(
            name=_text(data["name"], f"{where}.name"),
            physical=_text(data["physical"], f"{where}.physical"),
            producers=_texts(data["producers"], f"{where}.producers"),
            columns=tuple(Column.from_dict(item, f"{where}.columns[{i}]") for i, item in enumerate(columns)),
        )


@dataclass(frozen=True)
class DescribedEdge:
    """One read or ordering of ``consumer``; ``producer`` is null only for an external input."""

    consumer: str
    producer: str | None
    target: str | None
    reference: str
    kind: str
    origin: str

    def key(self) -> tuple[str, str, str, str, str, str]:
        """Return a total ordering key."""
        return (self.consumer, self.producer or "", self.target or "", self.kind, self.origin, self.reference)

    def to_dict(self) -> dict[str, object]:
        """Return the serializable form."""
        return {
            "consumer": self.consumer,
            "kind": self.kind,
            "origin": self.origin,
            "producer": self.producer,
            "reference": self.reference,
            "target": self.target,
        }

    @classmethod
    def from_dict(cls, value: object, where: str = "edge") -> DescribedEdge:
        """Validate and rebuild an edge."""
        data = _object(value, where, ("consumer", "producer", "target", "reference", "kind", "origin"))
        return cls(
            consumer=_text(data["consumer"], f"{where}.consumer"),
            producer=_optional_text(data["producer"], f"{where}.producer"),
            target=_optional_text(data["target"], f"{where}.target"),
            reference=_text(data["reference"], f"{where}.reference"),
            kind=_choice(data["kind"], f"{where}.kind", EDGE_KINDS),
            origin=_choice(data["origin"], f"{where}.origin", ORIGINS),
        )


@dataclass(frozen=True)
class DescribedJob:
    """A deployable unit: the tasks one job runs."""

    key: str
    name: str
    tasks: tuple[str, ...]

    def to_dict(self) -> dict[str, object]:
        """Return the serializable form."""
        return {"key": self.key, "name": self.name, "tasks": list(self.tasks)}

    @classmethod
    def from_dict(cls, value: object, where: str = "job") -> DescribedJob:
        """Validate and rebuild a job."""
        data = _object(value, where, ("key", "name", "tasks"))
        return cls(
            key=_text(data["key"], f"{where}.key"),
            name=_text(data["name"], f"{where}.name"),
            tasks=_texts(data["tasks"], f"{where}.tasks"),
        )


@dataclass(frozen=True)
class ProjectDescription:
    """A whole project, independent of the engine that runs it; lists keep a stable order."""

    tasks: tuple[DescribedTask, ...] = ()
    outputs: tuple[DescribedOutput, ...] = ()
    edges: tuple[DescribedEdge, ...] = ()
    jobs: tuple[DescribedJob, ...] = ()

    def __post_init__(self) -> None:
        """Sort every list so equal projects compare and serialize equal, then check the cross-references."""
        object.__setattr__(self, "tasks", tuple(sorted(self.tasks, key=lambda item: item.id)))
        object.__setattr__(self, "outputs", tuple(sorted(self.outputs, key=lambda item: item.name)))
        object.__setattr__(self, "edges", tuple(sorted(set(self.edges), key=DescribedEdge.key)))
        object.__setattr__(self, "jobs", tuple(sorted(self.jobs, key=lambda item: item.key)))
        _check_references(self)

    def task(self, task_id: str) -> DescribedTask:
        """Return the task with this identity."""
        for item in self.tasks:
            if item.id == task_id:
                return item
        msg = f"no task {task_id!r}"
        raise _fail(msg)

    def to_dict(self) -> dict[str, object]:
        """Return the serializable form at :data:`DESCRIPTION_VERSION`."""
        return {
            "edges": [item.to_dict() for item in self.edges],
            "format": FORMAT,
            "jobs": [item.to_dict() for item in self.jobs],
            "outputs": [item.to_dict() for item in self.outputs],
            "tasks": [item.to_dict() for item in self.tasks],
            "version": DESCRIPTION_VERSION,
        }

    def to_json(self) -> str:
        """Return sorted, indented JSON that is identical for identical descriptions."""
        return json.dumps(self.to_dict(), indent=2, sort_keys=True) + "\n"


def _unique(names: Sequence[str], what: str) -> set[str]:
    seen: set[str] = set()
    for name in names:
        if name in seen:
            msg = f"{what} {name!r} appears more than once"
            raise _fail(msg)
        seen.add(name)
    return seen


def _check_references(description: ProjectDescription) -> None:
    tasks = _unique([item.id for item in description.tasks], "task")
    _unique([item.name for item in description.outputs], "output")
    _unique([item.key for item in description.jobs], "job")

    def known(task_id: str | None, where: str) -> None:
        if task_id not in tasks:
            msg = f"{where} names unknown task {task_id!r}"
            raise _fail(msg)

    for output in description.outputs:
        for producer in output.producers:
            known(producer, f"output {output.name}")
    for edge in description.edges:
        known(edge.consumer, f"edge {edge.consumer} <- {edge.reference}")
        if edge.producer is None:
            if edge.kind != "external":
                msg = f"edge {edge.consumer} <- {edge.reference} has no producer; only an external edge may"
                raise _fail(msg)
        else:
            known(edge.producer, f"edge {edge.consumer} <- {edge.reference}")
    for job in description.jobs:
        for task_id in job.tasks:
            known(task_id, f"job {job.key}")


def parse_description(data: Mapping[str, Any] | object) -> ProjectDescription:
    """Validate a decoded description and rebuild it; an unknown format or version is refused."""
    if not isinstance(data, dict):
        msg = "the document must be a JSON object"
        raise _fail(msg)
    raw = cast("dict[str, Any]", data)
    if raw.get("format") != FORMAT:
        msg = f"format must be {FORMAT!r}, got {raw.get('format')!r}"
        raise _fail(msg)
    version = raw.get("version")
    if isinstance(version, bool) or version not in SUPPORTED_VERSIONS:
        supported = ", ".join(str(item) for item in SUPPORTED_VERSIONS)
        msg = f"unsupported project description version {version!r}; supported: {supported}"
        raise ValidationError(msg)
    body = _object(raw, "the document", ("format", "version", "tasks", "outputs", "edges"), ("jobs",))
    return ProjectDescription(
        tasks=tuple(
            DescribedTask.from_dict(v, f"tasks[{i}]", cast("int", version))
            for i, v in enumerate(_list(body["tasks"], "tasks"))
        ),
        outputs=tuple(
            DescribedOutput.from_dict(v, f"outputs[{i}]") for i, v in enumerate(_list(body["outputs"], "outputs"))
        ),
        edges=tuple(DescribedEdge.from_dict(v, f"edges[{i}]") for i, v in enumerate(_list(body["edges"], "edges"))),
        jobs=tuple(DescribedJob.from_dict(v, f"jobs[{i}]") for i, v in enumerate(_list(body.get("jobs", []), "jobs"))),
    )


def load_description(source: Path | str) -> ProjectDescription:
    """Read a description from a file path, or from JSON text when ``source`` starts with ``{``."""
    text = source if isinstance(source, str) and source.lstrip().startswith("{") else None
    if text is None:
        path = Path(source)
        try:
            text = path.read_text(encoding="utf-8")
        except OSError as error:
            msg = f"cannot read {path}: {error.strerror or error}"
            raise _fail(msg) from error
    try:
        data = json.loads(text)
    except json.JSONDecodeError as error:
        msg = f"not valid JSON: {error}"
        raise _fail(msg) from error
    return parse_description(data)
