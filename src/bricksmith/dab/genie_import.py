"""Import a deployed Genie agent's ``serialized_space`` into a Python declaration.

:func:`import_space` maps a Get Genie Space response (or a bare ``serialized_space`` body) to a
:class:`~bricksmith.dab.genie.GenieSpaceSpec` whose sources are literal identifiers and whose items keep their
deployed ids (``uid``), so rendering the declaration gives back the same body. A field the model does not represent
is kept as an :class:`~bricksmith.dab.genie.ExtraField` and reported (``genie_import_unknown``); a known field whose
shape the model cannot hold is refused (``genie_import_shape``); and every path where the rendered declaration
differs from the input is reported (``genie_import_normalized``). :func:`to_python` writes the declaration file.

Only :class:`SdkAgentReader` calls a workspace, and only to read; nothing is ever written to it.
"""

from __future__ import annotations

import dataclasses
import json
import re
from typing import TYPE_CHECKING, Any, Final, Protocol

from bricksmith.dab.genie import (
    SCHEMA,
    SPACE_VERSION,
    Benchmark,
    ColumnConfig,
    ExampleSql,
    ExtraField,
    GenieSpaceSpec,
    JoinSpec,
    McpConnection,
    QueryParameter,
    SampleQuestion,
    SqlExpression,
    SqlFilter,
    SqlFunction,
    SqlMeasure,
    TableSource,
    item_key,
    path_of,
    render_space,
)
from bricksmith.dab.jobs import Findings
from bricksmith.errors import ConfigError

if TYPE_CHECKING:
    from collections.abc import Mapping

    from bricksmith.context import ExecutionContext

Segments = tuple[tuple[str, str | None], ...]

_RELATIONSHIP = re.compile(r"--rt=FROM_RELATIONSHIP_TYPE_([A-Z_]+)--")
#: The Get Genie Space response fields copied onto the declaration.
META: Final = ("title", "description", "warehouse_id", "parent_path")
DEFAULT_WAREHOUSE: Final = "${var.warehouse_id}"


class ShapeError(ValueError):
    """A known field holds a value the model cannot represent."""


def default_key(title: str) -> str:
    """Return a resource key derived from ``title``: lowercase letters, digits and ``_``, starting with a letter."""
    key = re.sub(r"[^A-Za-z0-9_]+", "_", title).strip("_").lower()
    if not key:
        return "agent"
    return key if key[0].isalpha() else f"agent_{key}"


def split_document(document: Mapping[str, Any]) -> tuple[dict[str, str], dict[str, Any]]:
    """Return ``(metadata, body)`` of a Get Genie Space response, or ``({}, document)`` for a bare body."""
    if "serialized_space" not in document:
        return {}, dict(document)
    raw = document["serialized_space"]
    body = json.loads(raw) if isinstance(raw, str) else raw
    if not isinstance(body, dict):
        msg = "serialized_space is not a JSON object"
        raise ShapeError(msg)
    meta = {name: str(document[name]) for name in (*META, "space_id") if document.get(name)}
    return meta, body


class _Reader:
    """Maps one body; unknown fields become extras, impossible shapes raise :class:`ShapeError`."""

    def __init__(self) -> None:
        self.extra: list[ExtraField] = []

    def node(self, value: Any, shape: str, path: Segments) -> dict[str, Any]:  # noqa: ANN401 - JSON
        if not isinstance(value, dict):
            msg = f"{path_of(path) or 'the body'} must be an object"
            raise ShapeError(msg)
        for name in sorted(set(value) - SCHEMA[shape]):
            self.extra.append(ExtraField(path_of((*path, (name, None))), json.dumps(value[name], sort_keys=True)))
        return value

    def items(
        self, parent: dict[str, Any], name: str, shape: str, path: Segments
    ) -> list[tuple[dict[str, Any], Segments]]:
        value = parent.get(name, [])
        if not isinstance(value, list):
            msg = f"{path_of((*path, (name, None)))} must be an array"
            raise ShapeError(msg)
        found = []
        child = f"{shape}.{name}[]" if shape else f"{name}[]"
        for item in value:
            key = item_key(item)
            if key is None:
                msg = f"an item of {path_of((*path, (name, None)))} has no id, identifier or name"
                raise ShapeError(msg)
            here = (*path, (name, key))
            found.append((self.node(item, child, here), here))
        return found

    @staticmethod
    def text(value: Any, where: str) -> str:  # noqa: ANN401 - JSON
        if value is None:
            return ""
        if isinstance(value, str):
            return value
        if isinstance(value, list) and all(isinstance(item, str) for item in value):
            return "".join(value)
        msg = f"{where} must be a string or an array of strings"
        raise ShapeError(msg)

    @staticmethod
    def strings(value: Any, where: str) -> tuple[str, ...]:  # noqa: ANN401 - JSON
        if value is None:
            return ()
        if isinstance(value, list) and all(isinstance(item, str) for item in value):
            return tuple(value)
        msg = f"{where} must be an array of strings"
        raise ShapeError(msg)

    def sub(self, parent: dict[str, Any], name: str, shape: str, path: Segments) -> dict[str, Any]:
        child = f"{shape}.{name}" if shape else name
        return self.node(parent.get(name, {}), child, (*path, (name, None)))

    # -- sections ------------------------------------------------------------------------------

    def sources(self, data: dict[str, Any], kind: str) -> tuple[TableSource, ...]:
        found = []
        for entry, path in self.items(data, kind, "data_sources", (("data_sources", None),)):
            columns = tuple(
                ColumnConfig(
                    name=str(column["column_name"]),
                    description=self.text(column.get("description"), path_of(where)),
                    synonyms=self.strings(column.get("synonyms"), path_of(where)),
                    format_assistance=bool(column.get("enable_format_assistance")),
                    entity_matching=bool(column.get("enable_entity_matching")),
                    exclude=bool(column.get("exclude")),
                )
                for column, where in self.items(entry, "column_configs", f"data_sources.{kind}[]", path)
            )
            description = self.text(entry.get("description"), path_of(path))
            found.append(TableSource(identifier=str(entry["identifier"]), description=description, columns=columns))
        return tuple(found)

    def connections(self, data: dict[str, Any]) -> tuple[McpConnection, ...]:
        return tuple(
            McpConnection(
                connection_name=str(entry["connection_name"]),
                guidance=self.text(entry.get("guidance"), path_of(path)),
                disabled_tools=self.strings(entry.get("disabled_tools"), path_of(path)),
            )
            for entry, path in self.items(data, "mcp_connections", "data_sources", (("data_sources", None),))
        )

    def parameters(self, entry: dict[str, Any], path: Segments) -> tuple[QueryParameter, ...]:
        found = []
        shape = "instructions.example_question_sqls[]"
        for item, where in self.items(entry, "parameters", shape, path):
            default = self.sub(item, "default_value", f"{shape}.parameters[]", where)
            found.append(
                QueryParameter(
                    name=str(item["name"]),
                    type_hint=str(item.get("type_hint", "STRING")),
                    description=self.text(item.get("description"), path_of(where)),
                    default=self.strings(default.get("values"), path_of(where)),
                )
            )
        return tuple(found)

    def examples(self, block: dict[str, Any], top: Segments) -> tuple[ExampleSql, ...]:
        return tuple(
            ExampleSql(
                question=self.text(entry.get("question"), path_of(path)),
                sql=self.text(entry.get("sql"), path_of(path)),
                usage_guidance=self.text(entry.get("usage_guidance"), path_of(path)),
                parameters=self.parameters(entry, path),
                uid=str(entry["id"]),
            )
            for entry, path in self.items(block, "example_question_sqls", "instructions", top)
        )

    def joins(self, block: dict[str, Any], top: Segments) -> tuple[JoinSpec, ...]:
        found = []
        for entry, path in self.items(block, "join_specs", "instructions", top):
            sides = [self.sub(entry, side, "instructions.join_specs[]", path) for side in ("left", "right")]
            sql = self.strings(entry.get("sql"), path_of(path))
            match = _RELATIONSHIP.fullmatch(sql[1]) if len(sql) == 2 else None  # noqa: PLR2004 - condition and type
            if match is None:
                msg = f"{path_of(path)}.sql must be the condition and one --rt=FROM_RELATIONSHIP_TYPE_...-- annotation"
                raise ShapeError(msg)
            left, right = (str(side.get("identifier", "")) for side in sides)
            found.append(
                JoinSpec(
                    left=left,
                    right=right,
                    condition=sql[0],
                    relationship=match.group(1),
                    comment=self.text(entry.get("comment"), path_of(path)),
                    instruction=self.text(entry.get("instruction"), path_of(path)),
                    left_alias=_alias_or_empty(left, sides[0].get("alias")),
                    right_alias=_alias_or_empty(right, sides[1].get("alias")),
                    uid=str(entry["id"]),
                )
            )
        return tuple(found)

    def snippets(self, block: dict[str, Any], top: Segments) -> dict[str, tuple[Any, ...]]:
        snippets = self.sub(block, "sql_snippets", "instructions", top)
        where: Segments = (*top, ("sql_snippets", None))
        found: dict[str, tuple[Any, ...]] = {}
        for name, kind in (("filters", SqlFilter), ("expressions", SqlExpression), ("measures", SqlMeasure)):
            items = []
            for entry, path in self.items(snippets, name, "instructions.sql_snippets", where):
                fields: dict[str, Any] = {
                    "sql": self.text(entry.get("sql"), path_of(path)),
                    "display_name": self.text(entry.get("display_name"), path_of(path)),
                    "synonyms": self.strings(entry.get("synonyms"), path_of(path)),
                    "instruction": self.text(entry.get("instruction"), path_of(path)),
                    "uid": str(entry["id"]),
                }
                if kind is not SqlFilter:
                    fields["alias"] = self.text(entry.get("alias"), path_of(path))
                items.append(kind(**fields))
            found[name] = tuple(items)
        return found

    def instructions(self, body: dict[str, Any]) -> dict[str, Any]:
        top: Segments = (("instructions", None),)
        block = self.sub(body, "instructions", "", ())
        texts = self.items(block, "text_instructions", "instructions", top)
        if len(texts) > 1:
            msg = "instructions.text_instructions holds more than one text instruction"
            raise ShapeError(msg)
        fields: dict[str, Any] = {}
        if texts:
            entry, path = texts[0]
            fields["instructions"] = (self.text(entry.get("content"), path_of(path)),)
            fields["instructions_uid"] = str(entry["id"])
        fields["examples"] = self.examples(block, top)
        fields["functions"] = tuple(
            SqlFunction(str(entry["identifier"]), str(entry["id"]))
            for entry, _ in self.items(block, "sql_functions", "instructions", top)
        )
        fields["joins"] = self.joins(block, top)
        fields.update(self.snippets(block, top))
        return fields

    def benchmarks(self, body: dict[str, Any]) -> tuple[Benchmark, ...]:
        block = self.sub(body, "benchmarks", "", ())
        found = []
        for entry, path in self.items(block, "questions", "benchmarks", (("benchmarks", None),)):
            answers = self.items(entry, "answer", "benchmarks.questions[]", path)
            if len(answers) != 1 or answers[0][0].get("format") != "SQL":
                msg = f"{path_of(path)} must have exactly one SQL answer"
                raise ShapeError(msg)
            answer, where = answers[0]
            question = self.text(entry.get("question"), path_of(path))
            found.append(Benchmark(question, self.text(answer.get("content"), path_of(where)), uid=str(entry["id"])))
        return tuple(found)

    def body(self, body: dict[str, Any]) -> dict[str, Any]:
        self.node(body, "", ())
        if body.get("version") != SPACE_VERSION:
            msg = f"serialized_space version {body.get('version')!r} is not {SPACE_VERSION}"
            raise ShapeError(msg)
        config = self.sub(body, "config", "", ())
        data = self.sub(body, "data_sources", "", ())
        fields: dict[str, Any] = {
            "sample_questions": tuple(
                SampleQuestion(self.text(entry.get("question"), path_of(path)), str(entry["id"]))
                for entry, path in self.items(config, "sample_questions", "config", (("config", None),))
            ),
            "sources": self.sources(data, "tables"),
            "metric_views": self.sources(data, "metric_views"),
            "mcp_connections": self.connections(data),
            "benchmarks": self.benchmarks(body),
        }
        fields.update(self.instructions(body))
        return fields


def _alias_or_empty(identifier: str, alias: Any) -> str:  # noqa: ANN401 - JSON
    """Return the alias only when it differs from the one the renderer derives."""
    text = str(alias or "")
    return "" if text == identifier.rsplit(".", 1)[-1] else text


def _differences(before: Any, after: Any, path: Segments, found: list[str]) -> None:  # noqa: ANN401 - JSON
    if before == after:
        return
    if isinstance(before, dict) and isinstance(after, dict):
        for name in sorted(set(before) | set(after)):
            _differences(before.get(name), after.get(name), (*path, (name, None)), found)
        return
    if isinstance(before, list) and isinstance(after, list) and path:
        keys = [item_key(item) for item in (*before, *after)]
        if None not in keys:
            left = {item_key(item): item for item in before}
            right = {item_key(item): item for item in after}
            name = path[-1][0]
            for key in sorted(set(left) | set(right), key=str):
                _differences(left.get(key), right.get(key), (*path[:-1], (name, key)), found)
            if [item_key(i) for i in before] != [item_key(i) for i in after] and set(left) == set(right):
                found.append(f"{path_of(path)} (order)")
            return
    found.append(path_of(path) or "the body")


def differences(before: dict[str, Any], after: dict[str, Any]) -> list[str]:
    """Return the paths where ``after`` differs from ``before``."""
    found: list[str] = []
    _differences(before, after, (), found)
    return found


def import_space(document: Mapping[str, Any], findings: Findings, key: str | None = None) -> GenieSpaceSpec | None:
    """Return the declaration of ``document``, or ``None`` after recording why it cannot be imported."""
    try:
        meta, body = split_document(document)
    except (ValueError, TypeError) as error:
        findings.error("genie_import_shape", key or "agent", f"serialized_space is not valid JSON: {error}")
        return None
    title = meta.get("title", "")
    key = key or default_key(title)
    reader = _Reader()
    try:
        fields = reader.body(body)
    except (ShapeError, KeyError, TypeError, IndexError) as error:
        findings.error("genie_import_shape", key, str(error))
        return None
    for extra in reader.extra:
        findings.warning("genie_import_unknown", key, f"{extra.path} is not modeled; kept as an ExtraField")
    spec = GenieSpaceSpec(
        key=key,
        title=title or key,
        warehouse_id=meta.get("warehouse_id", DEFAULT_WAREHOUSE),
        description=meta.get("description", ""),
        parent_path=meta.get("parent_path", ""),
        extra=tuple(reader.extra),
        **fields,
    )
    from bricksmith.graph.model import TaskGraph  # noqa: PLC0415 - identifier sources need no project graph

    rendered = Findings()
    resource = render_space(spec, TaskGraph(), rendered)
    if resource is None:
        for item in rendered.items:
            findings.error(item.code, key, f"the imported declaration does not render: {item.message}")
        return None
    for path in differences(body, json.loads(resource.serialized_space)):
        findings.warning("genie_import_normalized", key, f"{path} renders differently from the deployed agent")
    return spec


# -- the declaration source --------------------------------------------------------------------------------------------


def _literal(value: Any, depth: int, names: set[str]) -> str:  # noqa: ANN401 - a declaration value
    pad, inner = "    " * depth, "    " * (depth + 1)
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        names.add(type(value).__name__)
        changed = [
            (item.name, getattr(value, item.name))
            for item in dataclasses.fields(value)
            if getattr(value, item.name) != item.default
        ]
        if not changed:
            return f"{type(value).__name__}()"
        body = "".join(f"{inner}{name}={_literal(field, depth + 1, names)},\n" for name, field in changed)
        return f"{type(value).__name__}(\n{body}{pad})"
    if isinstance(value, tuple):
        if not value:
            return "()"
        body = "".join(f"{inner}{_literal(item, depth + 1, names)},\n" for item in value)
        return f"(\n{body}{pad})"
    return repr(value)


def to_python(spec: GenieSpaceSpec, origin: str = "") -> str:
    """Return the source of a declaration file defining ``spec`` (only non-default fields, deterministic)."""
    names: set[str] = set()
    value = _literal(spec, 0, names)
    imports = "".join(f"    {name},\n" for name in sorted(names))
    source = f" from {origin}" if origin else ""
    return (
        f"# Genie agent {spec.title!r} imported{source} by `bricksmith bundle genie-import`.\n\n"
        f"from bricksmith.dab.genie import (\n{imports})\n\n"
        f"{spec.key.upper()} = {value}\n"
    )


# -- reading a deployed agent ------------------------------------------------------------------------------------------


class AgentReader(Protocol):
    """What the import needs from a workspace."""

    def read(self, space_id: str) -> dict[str, Any]:
        """Return the Get Genie Space response of ``space_id``, ``serialized_space`` included."""
        ...


class SdkAgentReader:
    """:class:`AgentReader` over a Databricks SDK ``WorkspaceClient`` (``GET /api/2.0/genie/spaces/{id}``)."""

    def __init__(self, client: Any) -> None:  # noqa: ANN401 - a WorkspaceClient or a fake
        """Wrap ``client``."""
        self.client = client

    def read(self, space_id: str) -> dict[str, Any]:
        """Read the agent with ``include_serialized_space=true`` (needs CAN EDIT on it)."""
        found = self.client.api_client.do(
            "GET", f"/api/2.0/genie/spaces/{space_id}", query={"include_serialized_space": "true"}
        )
        return dict(found or {})


def connect(context: ExecutionContext) -> AgentReader:
    """Build the SDK reader for the context's explicit profile (never a fallback profile)."""
    if context.profile is None:
        msg = "genie-import needs an explicit Databricks profile to read an agent: pass --profile, or use --file"
        raise ConfigError(msg)
    from bricksmith.clients import Clients  # noqa: PLC0415 - heavy integration loaded where used

    return SdkAgentReader(Clients(context).workspace())
