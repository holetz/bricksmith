"""Genie spaces as code: declarations in Python, rendered to a deterministic ``serialized_space`` body.

A project lists Python files under ``[bundle] genie_spaces`` in ``bricksmith.toml``; every module-level
:class:`GenieSpaceSpec` in them is a space. :func:`render_space` resolves table sources (graph tasks become
the physical tables the project mappings give their outputs), checks the Databricks API limits and returns a
:class:`~bricksmith.dab.model.GenieSpaceResource` whose body is canonical JSON: sorted arrays, ids derived
from content and sorted keys, so rendering twice is byte-identical.

Nothing here imports Spark or ``databricks-bundles``.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

from bricksmith.dab.model import GENIE_LEVELS, GeniePermission, GenieSpaceResource

if TYPE_CHECKING:
    from collections.abc import Iterable

    from bricksmith.dab.jobs import Findings
    from bricksmith.graph.model import TaskGraph

#: The ``serialized_space`` schema version this renderer writes.
SPACE_VERSION: Final = 2
#: Documented API limits: one element's length, a repeated field's size, benchmark questions and the description.
MAX_STRING: Final = 25_000
MAX_ITEMS: Final = 10_000
MAX_BENCHMARKS: Final = 500
MAX_DESCRIPTION_BYTES: Final = 16_384
RELATIONSHIPS: Final = ("ONE_TO_ONE", "ONE_TO_MANY", "MANY_TO_ONE", "MANY_TO_MANY")
_KEY = re.compile(r"[A-Za-z][A-Za-z0-9_]*")
_IDENTIFIER = re.compile(r"[^.\s]+\.[^.\s]+\.[^.\s]+")
_BENCHMARK_ID = re.compile(r"[A-Za-z][A-Za-z0-9_-]*")
_UID = re.compile(r"[0-9a-f]{32}")
_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_TYPE_HINT = re.compile(r"[A-Z][A-Z_]*")
_ID_LENGTH = 32
#: The array item fields an :class:`ExtraField` path selector ``name[key]`` matches, first present wins.
SELECTORS: Final = ("id", "identifier", "column_name", "connection_name", "name", "format")
_COLUMN = frozenset(
    {"column_name", "description", "synonyms", "enable_format_assistance", "enable_entity_matching", "exclude"}
)
_SNIPPET = frozenset({"id", "sql", "display_name", "synonyms", "instruction"})
_SIDE = frozenset({"identifier", "alias"})
#: Every key the model renders, by shape path (``[]`` marks an array item); the rest travels as an ExtraField.
SCHEMA: Final[dict[str, frozenset[str]]] = {
    "": frozenset({"version", "config", "data_sources", "instructions", "benchmarks"}),
    "config": frozenset({"sample_questions"}),
    "config.sample_questions[]": frozenset({"id", "question"}),
    "data_sources": frozenset({"tables", "metric_views", "mcp_connections"}),
    "data_sources.tables[]": frozenset({"identifier", "description", "column_configs"}),
    "data_sources.tables[].column_configs[]": _COLUMN,
    "data_sources.metric_views[]": frozenset({"identifier", "description", "column_configs"}),
    "data_sources.metric_views[].column_configs[]": _COLUMN,
    "data_sources.mcp_connections[]": frozenset({"connection_name", "guidance", "disabled_tools"}),
    "instructions": frozenset(
        {"text_instructions", "example_question_sqls", "sql_functions", "join_specs", "sql_snippets"}
    ),
    "instructions.text_instructions[]": frozenset({"id", "content"}),
    "instructions.example_question_sqls[]": frozenset({"id", "question", "sql", "usage_guidance", "parameters"}),
    "instructions.example_question_sqls[].parameters[]": frozenset(
        {"name", "type_hint", "description", "default_value"}
    ),
    "instructions.example_question_sqls[].parameters[].default_value": frozenset({"values"}),
    "instructions.sql_functions[]": frozenset({"id", "identifier"}),
    "instructions.join_specs[]": frozenset({"id", "left", "right", "sql", "comment", "instruction"}),
    "instructions.join_specs[].left": _SIDE,
    "instructions.join_specs[].right": _SIDE,
    "instructions.sql_snippets": frozenset({"filters", "expressions", "measures"}),
    "instructions.sql_snippets.filters[]": _SNIPPET,
    "instructions.sql_snippets.expressions[]": _SNIPPET | {"alias"},
    "instructions.sql_snippets.measures[]": _SNIPPET | {"alias"},
    "benchmarks": frozenset({"questions"}),
    "benchmarks.questions[]": frozenset({"id", "question", "answer"}),
    "benchmarks.questions[].answer[]": frozenset({"format", "content"}),
}


@dataclass(frozen=True)
class ColumnConfig:
    """Hints for one column of a source: description, synonyms and the two assistance switches."""

    name: str
    description: str = ""
    synonyms: tuple[str, ...] = ()
    format_assistance: bool = False
    entity_matching: bool = False
    exclude: bool = False


@dataclass(frozen=True)
class TableSource:
    """A table the space answers from: a graph ``task`` id or a literal three-part ``identifier``.

    A task with several outputs needs ``output`` to choose one (short or qualified logical name).
    """

    task: str = ""
    identifier: str = ""
    output: str = ""
    description: str = ""
    columns: tuple[ColumnConfig, ...] = ()


@dataclass(frozen=True)
class QueryParameter:
    """A ``:name`` parameter of an example query; ``default`` holds its default values."""

    name: str
    type_hint: str = "STRING"
    description: str = ""
    default: tuple[str, ...] = ()


@dataclass(frozen=True)
class ExampleSql:
    """A question with the SQL that answers it; ``parameters`` make it a trusted parameterized query.

    ``uid`` is the deployed 32-hex id kept verbatim (an imported agent); empty derives the id from the content.
    """

    question: str
    sql: str
    usage_guidance: str = ""
    parameters: tuple[QueryParameter, ...] = ()
    uid: str = ""


@dataclass(frozen=True)
class JoinSpec:
    """A join between two declared sources, each named by its ``task`` id or ``identifier``."""

    left: str
    right: str
    condition: str
    relationship: str = "MANY_TO_ONE"
    comment: str = ""
    instruction: str = ""
    left_alias: str = ""
    right_alias: str = ""
    uid: str = ""


@dataclass(frozen=True)
class Benchmark:
    """A benchmark question and the SQL whose result is the right answer.

    ``id`` is an optional stable identifier: the rendered id and the stored verdict key derive from it, so rewording
    the question or editing the SQL keeps the benchmark's identity. Without it the id derives from the content.
    """

    question: str
    sql: str
    id: str = ""
    uid: str = ""


@dataclass(frozen=True)
class SampleQuestion:
    """A sample question with its deployed id; a plain string in ``sample_questions`` derives the id."""

    question: str
    uid: str = ""


@dataclass(frozen=True)
class SqlFunction:
    """A Unity Catalog function with its deployed id; a plain string in ``functions`` derives the id."""

    identifier: str
    uid: str = ""


@dataclass(frozen=True)
class SqlFilter:
    """A reusable boolean condition (a filter SQL expression)."""

    sql: str
    display_name: str = ""
    synonyms: tuple[str, ...] = ()
    instruction: str = ""
    uid: str = ""


@dataclass(frozen=True)
class SqlExpression:
    """A reusable per-row field (a dimension SQL expression) named ``alias``."""

    alias: str
    sql: str
    display_name: str = ""
    synonyms: tuple[str, ...] = ()
    instruction: str = ""
    uid: str = ""


@dataclass(frozen=True)
class SqlMeasure:
    """A reusable aggregation (a measure SQL expression) named ``alias``."""

    alias: str
    sql: str
    display_name: str = ""
    synonyms: tuple[str, ...] = ()
    instruction: str = ""
    uid: str = ""


@dataclass(frozen=True)
class McpConnection:
    """An MCP connection the agent can use in Agent mode; ``disabled_tools`` turns tools off."""

    connection_name: str
    guidance: str = ""
    disabled_tools: tuple[str, ...] = ()


@dataclass(frozen=True)
class ExtraField:
    """A serialized field the model does not represent, kept verbatim.

    ``path`` is dotted object keys; ``name[key]`` selects the array item whose first :data:`SELECTORS` field equals
    ``key``. ``value`` is JSON text. The import writes one for every unknown field so nothing is dropped.
    """

    path: str
    value: str


@dataclass(frozen=True)
class GenieSpaceSpec:
    """One Genie space.

    ``warehouse_id`` may be a bundle variable reference. ``instructions`` are lines of the space's single text
    instruction (``instructions_uid`` keeps its deployed id). ``functions`` are Unity Catalog function identifiers.
    ``filters``, ``expressions`` and ``measures`` are SQL expressions, ``mcp_connections`` Agent mode tools and
    ``extra`` serialized fields the model does not represent. ``targets`` limits the deploy targets.
    ``permissions`` are the principals' levels on the space, rendered into the bundle resource.
    """

    key: str
    title: str
    warehouse_id: str
    description: str = ""
    parent_path: str = ""
    sources: tuple[TableSource, ...] = ()
    instructions: tuple[str, ...] = ()
    examples: tuple[ExampleSql, ...] = ()
    joins: tuple[JoinSpec, ...] = ()
    functions: tuple[str | SqlFunction, ...] = ()
    sample_questions: tuple[str | SampleQuestion, ...] = ()
    benchmarks: tuple[Benchmark, ...] = ()
    targets: tuple[str, ...] = ()
    metric_views: tuple[TableSource, ...] = ()
    filters: tuple[SqlFilter, ...] = ()
    expressions: tuple[SqlExpression, ...] = ()
    measures: tuple[SqlMeasure, ...] = ()
    mcp_connections: tuple[McpConnection, ...] = ()
    instructions_uid: str = ""
    extra: tuple[ExtraField, ...] = ()
    permissions: tuple[GeniePermission, ...] = ()


def space_id(space_key: str, kind: str, *parts: str) -> str:
    """Return the stable 32-character lowercase hex id of one item, derived from its content."""
    digest = hashlib.sha256("\x00".join([space_key, kind, *parts]).encode()).hexdigest()
    return digest[:_ID_LENGTH]


def benchmark_keys(spec: GenieSpaceSpec) -> dict[str, str]:
    """Return question text -> stable key: the declared ``id`` when the benchmark has one, else the question itself."""
    return {item.question: item.id or item.question for item in spec.benchmarks}


def benchmark_id_keys(spec: GenieSpaceSpec) -> dict[str, str]:
    """Return rendered benchmark id -> stable key, deriving each id exactly as the renderer does.

    A published space deployed from this declaration carries these ids, so its benchmarks can be keyed by the stable
    key even when their wording differs from the candidate's.
    """
    found: dict[str, str] = {}
    for item in spec.benchmarks:
        if item.id:
            found[space_id(spec.key, "benchmark-id", item.id)] = item.id
        else:
            found[space_id(spec.key, "benchmark", item.question, item.sql)] = item.question
    return found


def _lines(text: str) -> list[str]:
    return text.splitlines(keepends=True) or [""]


def _alias(identifier: str) -> str:
    return identifier.rsplit(".", 1)[-1]


class _Render:
    """Renders one space; every failure is a finding named after the space."""

    def __init__(self, spec: GenieSpaceSpec, graph: TaskGraph, findings: Findings) -> None:
        self.spec = spec
        self.graph = graph
        self.findings = findings
        self.failed = False
        self.ids: set[str] = set()

    def fail(self, code: str, message: str) -> None:
        self.failed = True
        self.findings.error(code, self.spec.key, message)

    def new_id(self, kind: str, *parts: str) -> str:
        item = space_id(self.spec.key, kind, *parts)
        if item in self.ids:
            self.fail("genie_duplicate", f"two {kind} entries are identical: {parts[0]!r}")
        self.ids.add(item)
        return item

    def item_id(self, uid: str, kind: str, *parts: str) -> str:
        """Return ``uid`` verbatim when declared (checked and unique), else the content-derived id."""
        if not uid:
            return self.new_id(kind, *parts)
        if not _UID.fullmatch(uid):
            self.fail("genie_uid", f"uid {uid!r} of a {kind} must be 32 lowercase hex characters")
        if uid in self.ids:
            self.fail("genie_duplicate", f"two entries share the uid {uid!r}")
        self.ids.add(uid)
        return uid

    def text(self, value: str, what: str) -> list[str]:
        if not value.strip():
            self.fail("genie_empty", f"{what} is empty")
        lines = _lines(value)
        if any(len(line) > MAX_STRING for line in lines):
            self.fail("genie_limit", f"{what} has a line over {MAX_STRING} characters")
        return lines

    def words(self, values: Iterable[str], what: str) -> list[str]:
        found = sorted({item for item in values if item})
        for item in found:
            self.text(item, what)
        return found

    def check_count(self, name: str, count: int, limit: int = MAX_ITEMS) -> None:
        if count > limit:
            self.fail("genie_limit", f"{name} has {count} entries; the limit is {limit}")

    # -- sources -------------------------------------------------------------------------------

    def resolve(self, source: TableSource) -> str:
        if bool(source.task) == bool(source.identifier):
            self.fail("genie_source", "a table source names exactly one of task and identifier")
            return ""
        if source.identifier:
            if not _IDENTIFIER.fullmatch(source.identifier):
                self.fail("genie_source", f"identifier {source.identifier!r} must be catalog.schema.table")
            return source.identifier
        nodes = {node.id: node for node in self.graph.tasks}
        node = nodes.get(source.task)
        if node is None:
            self.fail("genie_source", f"source task {source.task!r} is not in the graph")
            return ""
        physical = {output.name: output.physical for output in self.graph.outputs}
        names = list(node.outputs)
        if source.output:
            names = [n for n in names if n == source.output or n.rsplit(".", 1)[-1] == source.output]
        if len(names) != 1:
            detail = "has no such output" if source.output else "needs `output` to choose one of its outputs"
            if not node.outputs:
                detail = "writes no table"
            self.fail("genie_source", f"source task {source.task!r} {detail}")
            return ""
        return physical[names[0]]

    def sources(self) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, str]]:
        refs: dict[str, str] = {}
        seen: set[str] = set()
        tables = self.source_list(self.spec.sources, refs, seen)
        views = self.source_list(self.spec.metric_views, refs, seen)
        return tables, views, refs

    def source_list(self, sources: Iterable[TableSource], refs: dict[str, str], seen: set[str]) -> list[dict[str, Any]]:
        found: dict[str, dict[str, Any]] = {}
        for source in sources:
            identifier = self.resolve(source)
            if not identifier:
                continue
            if identifier in seen:
                self.fail("genie_duplicate", f"table {identifier} is declared twice")
                continue
            seen.add(identifier)
            refs[source.task or source.identifier] = identifier
            refs.setdefault(identifier, identifier)
            entry: dict[str, Any] = {"identifier": identifier}
            if source.description:
                entry["description"] = self.text(source.description, f"description of {identifier}")
            configs: list[dict[str, Any]] = []
            names: set[str] = set()
            for column in source.columns:
                if column.name in names:
                    self.fail("genie_duplicate", f"column {identifier}.{column.name} is configured twice")
                names.add(column.name)
                configs.append(self.column(identifier, column))
            if configs:
                entry["column_configs"] = sorted(configs, key=lambda c: c["column_name"])
            found[identifier] = entry
        return [found[key] for key in sorted(found)]

    def column(self, identifier: str, column: ColumnConfig) -> dict[str, Any]:
        if not column.name:
            self.fail("genie_empty", f"a column of {identifier} has no name")
        config: dict[str, Any] = {"column_name": column.name}
        if column.description:
            config["description"] = self.text(column.description, f"description of {identifier}.{column.name}")
        synonyms = self.words(column.synonyms, f"a synonym of {identifier}.{column.name}")
        if synonyms:
            config["synonyms"] = synonyms
        if column.format_assistance:
            config["enable_format_assistance"] = True
        if column.entity_matching:
            config["enable_entity_matching"] = True
        if column.exclude:
            config["exclude"] = True
        return config

    def connections(self) -> list[dict[str, Any]]:
        found: dict[str, dict[str, Any]] = {}
        for connection in self.spec.mcp_connections:
            name = connection.connection_name
            if not name.strip():
                self.fail("genie_mcp", "an MCP connection has no connection_name")
                continue
            if name in found:
                self.fail("genie_mcp", f"MCP connection {name!r} is declared twice")
                continue
            entry: dict[str, Any] = {"connection_name": name}
            if connection.guidance:
                if len(connection.guidance) > MAX_STRING:
                    self.fail("genie_limit", f"guidance of MCP connection {name!r} is over {MAX_STRING} characters")
                entry["guidance"] = connection.guidance
            tools = self.words(connection.disabled_tools, f"a disabled tool of MCP connection {name!r}")
            if tools:
                entry["disabled_tools"] = tools
            found[name] = entry
        return [found[key] for key in sorted(found)]

    # -- instructions --------------------------------------------------------------------------

    def joins(self, refs: dict[str, str]) -> list[dict[str, Any]]:
        found: list[dict[str, Any]] = []
        for join in self.spec.joins:
            sides = [refs.get(join.left), refs.get(join.right)]
            if not all(sides):
                self.fail("genie_join", f"join {join.left} -> {join.right} names a source the space does not declare")
                continue
            if join.relationship not in RELATIONSHIPS:
                self.fail("genie_join", f"relationship {join.relationship!r} must be one of {', '.join(RELATIONSHIPS)}")
            left, right = (str(side) for side in sides)
            entry: dict[str, Any] = {
                "id": self.item_id(join.uid, "join", left, right, join.condition),
                "left": {"identifier": left, "alias": join.left_alias or _alias(left)},
                "right": {"identifier": right, "alias": join.right_alias or _alias(right)},
                "sql": [
                    "".join(self.text(join.condition, f"join condition {left} -> {right}")),
                    f"--rt=FROM_RELATIONSHIP_TYPE_{join.relationship}--",
                ],
            }
            if join.comment:
                entry["comment"] = self.text(join.comment, f"comment of join {left} -> {right}")
            if join.instruction:
                entry["instruction"] = self.text(join.instruction, f"instruction of join {left} -> {right}")
            found.append(entry)
        return sorted(found, key=lambda e: e["id"])

    def parameters(self, example: ExampleSql) -> list[dict[str, Any]]:
        found: list[dict[str, Any]] = []
        names: set[str] = set()
        where = f"example {example.question!r}"
        for parameter in example.parameters:
            if not _NAME.fullmatch(parameter.name):
                self.fail("genie_parameter", f"parameter {parameter.name!r} of {where} is not an identifier")
            elif parameter.name in names:
                self.fail("genie_parameter", f"parameter {parameter.name!r} of {where} is declared twice")
            elif not re.search(rf"(?<![:\w]):{parameter.name}(?!\w)", example.sql):
                self.fail(
                    "genie_parameter", f"parameter {parameter.name!r} of {where} is not used as :{parameter.name}"
                )
            names.add(parameter.name)
            if not _TYPE_HINT.fullmatch(parameter.type_hint):
                self.fail("genie_parameter", f"type_hint {parameter.type_hint!r} of {where} must be an uppercase name")
            entry: dict[str, Any] = {"name": parameter.name, "type_hint": parameter.type_hint}
            if parameter.description:
                entry["description"] = self.text(parameter.description, f"description of parameter {parameter.name}")
            if parameter.default:
                for value in parameter.default:
                    if len(value) > MAX_STRING:
                        self.fail(
                            "genie_limit", f"a default of parameter {parameter.name} is over {MAX_STRING} characters"
                        )
                entry["default_value"] = {"values": list(parameter.default)}
            found.append(entry)
        return found

    def examples(self) -> list[dict[str, Any]]:
        examples: list[dict[str, Any]] = []
        for example in self.spec.examples:
            entry: dict[str, Any] = {
                "id": self.item_id(example.uid, "example", example.question, example.sql),
                "question": self.text(example.question, "an example question"),
                "sql": self.text(example.sql, f"the SQL of example {example.question!r}"),
            }
            if example.usage_guidance:
                entry["usage_guidance"] = self.text(example.usage_guidance, "an example's usage guidance")
            parameters = self.parameters(example)
            if parameters:
                entry["parameters"] = parameters
            examples.append(entry)
        self.check_count("examples", len(examples))
        return sorted(examples, key=lambda e: e["id"])

    def snippet(self, kind: str, item: SqlFilter | SqlExpression | SqlMeasure) -> dict[str, Any]:
        alias = None if isinstance(item, SqlFilter) else item.alias
        label = item.display_name or alias or item.sql
        if not item.sql.strip():
            self.fail("genie_snippet", f"{kind} {label!r} has empty SQL")
        sql = _lines(item.sql)
        if any(len(line) > MAX_STRING for line in sql):
            self.fail("genie_limit", f"the SQL of {kind} {label!r} has a line over {MAX_STRING} characters")
        entry: dict[str, Any] = {
            "id": self.item_id(item.uid, kind, alias or "", item.sql, item.display_name),
            "sql": sql,
        }
        if alias and not _NAME.fullmatch(alias):
            self.fail("genie_snippet", f"alias {alias!r} of {kind} {label!r} is not an identifier")
        if alias:
            entry["alias"] = alias
        if item.display_name:
            entry["display_name"] = item.display_name
        synonyms = self.words(item.synonyms, f"a synonym of {kind} {label!r}")
        if synonyms:
            entry["synonyms"] = synonyms
        if item.instruction:
            entry["instruction"] = self.text(item.instruction, f"instruction of {kind} {label!r}")
        return entry

    def snippets(self) -> dict[str, Any]:
        groups = {
            "filters": [self.snippet("filter", item) for item in self.spec.filters],
            "expressions": [self.snippet("expression", item) for item in self.spec.expressions],
            "measures": [self.snippet("measure", item) for item in self.spec.measures],
        }
        for name, items in groups.items():
            self.check_count(name, len(items))
        return {name: sorted(items, key=lambda e: e["id"]) for name, items in groups.items() if items}

    def functions(self) -> list[dict[str, Any]]:
        declared = {
            (item, "") if isinstance(item, str) else (item.identifier, item.uid) for item in self.spec.functions
        }
        found = []
        for identifier, uid in sorted(declared):
            if not _IDENTIFIER.fullmatch(identifier):
                self.fail("genie_source", f"function {identifier!r} must be catalog.schema.function")
            found.append({"id": self.item_id(uid, "function", identifier), "identifier": identifier})
        return sorted(found, key=lambda e: (e["id"], e["identifier"]))

    def instructions(self, refs: dict[str, str]) -> dict[str, Any]:
        body: dict[str, Any] = {}
        if self.spec.instructions:
            content = [line for text in self.spec.instructions for line in self.text(text, "an instruction line")]
            uid = self.item_id(self.spec.instructions_uid, "text", *self.spec.instructions)
            body["text_instructions"] = [{"id": uid, "content": content}]
        sections = {
            "example_question_sqls": self.examples(),
            "sql_functions": self.functions(),
            "join_specs": self.joins(refs),
            "sql_snippets": self.snippets(),
        }
        body.update({name: value for name, value in sections.items() if value})
        return body

    def benchmark_id(self, item: Benchmark) -> str:
        if item.id and not _BENCHMARK_ID.fullmatch(item.id):
            self.fail("genie_benchmark", f"benchmark id {item.id!r} must match {_BENCHMARK_ID.pattern}")
        if item.uid:
            return self.item_id(item.uid, "benchmark")
        if not item.id:
            return self.new_id("benchmark", item.question, item.sql)
        return self.new_id("benchmark-id", item.id)

    def questions(self) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        samples = []
        for item in self.spec.sample_questions:
            question, uid = (item, "") if isinstance(item, str) else (item.question, item.uid)
            samples.append(
                {"id": self.item_id(uid, "sample", question), "question": self.text(question, "a sample question")}
            )
        benchmarks = [
            {
                "id": self.benchmark_id(item),
                "question": self.text(item.question, "a benchmark question"),
                "answer": [
                    {"format": "SQL", "content": self.text(item.sql, f"the SQL of benchmark {item.question!r}")}
                ],
            }
            for item in self.spec.benchmarks
        ]
        self.check_count("sample_questions", len(samples))
        self.check_count("benchmarks", len(benchmarks), MAX_BENCHMARKS)
        return sorted(samples, key=lambda e: e["id"]), sorted(benchmarks, key=lambda e: e["id"])

    def body(self) -> dict[str, Any]:
        tables, views, refs = self.sources()
        if not tables and not views:
            self.fail("genie_source", "a space needs at least one table or metric view source")
        self.check_count("tables", len(tables))
        self.check_count("metric_views", len(views))
        connections = self.connections()
        samples, benchmarks = self.questions()
        instructions = self.instructions(refs)
        sources: dict[str, Any] = {"tables": tables}
        if views:
            sources["metric_views"] = views
        if connections:
            sources["mcp_connections"] = connections
        body: dict[str, Any] = {"version": SPACE_VERSION, "data_sources": sources}
        if samples:
            body["config"] = {"sample_questions": samples}
        if instructions:
            body["instructions"] = instructions
        if benchmarks:
            body["benchmarks"] = {"questions": benchmarks}
        for extra in self.spec.extra:
            self.place(body, extra)
        return body

    def place(self, body: dict[str, Any], extra: ExtraField) -> None:
        """Insert one kept field; a path the model renders, or that reaches no object, is ``genie_extra``."""
        try:
            segments = parse_path(extra.path)
            value = json.loads(extra.value)
        except ValueError as error:
            self.fail("genie_extra", f"extra field {extra.path!r}: {error}")
            return
        *parents, (last, selector) = segments
        shape = ".".join(name + ("[]" if key is not None else "") for name, key in parents)
        if selector is not None or last in SCHEMA.get(shape, frozenset()):
            self.fail("genie_extra", f"extra field {extra.path!r} names a field the declaration models")
            return
        node: Any = body
        for name, key in parents:
            if not isinstance(node, dict):
                break
            node = node.setdefault(name, [] if key is not None else {})
            if key is not None:
                node = _select(node, key)
        if not isinstance(node, dict):
            self.fail("genie_extra", f"extra field {extra.path!r} reaches no object of the rendered body")
        elif last in node:
            self.fail("genie_extra", f"extra field {extra.path!r} is already rendered")
        else:
            node[last] = value

    def header(self) -> None:
        spec = self.spec
        if not _KEY.fullmatch(spec.key):
            self.fail("genie_key", f"key {spec.key!r} must match {_KEY.pattern}")
        if not spec.title.strip():
            self.fail("genie_empty", "title is empty")
        if not spec.warehouse_id.strip():
            self.fail("genie_empty", "warehouse_id is empty (a literal id or a bundle variable reference)")
        if len(spec.description.encode()) > MAX_DESCRIPTION_BYTES:
            self.fail("genie_limit", f"description is over {MAX_DESCRIPTION_BYTES} bytes")

    def permissions(self) -> tuple[GeniePermission, ...]:
        seen: set[tuple[str, str]] = set()
        for item in self.spec.permissions:
            named = [kind for kind in ("group", "user", "service_principal") if getattr(item, kind)]
            if item.level not in GENIE_LEVELS:
                self.fail("genie_permission", f"level {item.level!r} is not one of {', '.join(GENIE_LEVELS)}")
            if len(named) != 1:
                self.fail("genie_permission", "a permission names exactly one of group, user and service_principal")
                continue
            if (item.identity, item.principal) in seen:
                self.fail("genie_permission", f"{item.identity} {item.principal!r} is declared twice")
            seen.add((item.identity, item.principal))
            if item.api_caller and item.identity != "service_principal":
                self.fail(
                    "genie_permission",
                    f"api_caller is set on {item.identity} {item.principal!r}; only a service_principal calls the API",
                )
        return tuple(sorted(self.spec.permissions, key=lambda item: (item.identity, item.principal, item.level)))


def item_key(item: Any) -> str | None:  # noqa: ANN401 - any JSON value
    """Return the selector value of an array item: its first :data:`SELECTORS` field, else ``None``."""
    if isinstance(item, dict):
        for name in SELECTORS:
            if isinstance(item.get(name), str):
                return item[name]
    return None


def _select(items: Any, key: str) -> Any:  # noqa: ANN401 - any JSON value
    if isinstance(items, list):
        for item in items:
            if item_key(item) == key:
                return item
    return None


_SEGMENT = re.compile(r"([^.\[\]]+)(?:\[([^\[\]]*)\])?")


def parse_path(path: str) -> list[tuple[str, str | None]]:
    """Split an :class:`ExtraField` path into ``(name, selector or None)`` segments; malformed is ``ValueError``."""
    segments: list[tuple[str, str | None]] = []
    position = 0
    while True:
        match = _SEGMENT.match(path, position)
        if match is None:
            msg = "the path must be dotted names, each optionally followed by [key]"
            raise ValueError(msg)
        segments.append((match.group(1), match.group(2)))
        position = match.end()
        if position == len(path):
            return segments
        if path[position] != ".":
            msg = "the path must be dotted names, each optionally followed by [key]"
            raise ValueError(msg)
        position += 1


def path_of(segments: Iterable[tuple[str, str | None]]) -> str:
    """Join ``(name, selector)`` segments back into a path."""
    return ".".join(name if key is None else f"{name}[{key}]" for name, key in segments)


def serialize(body: dict[str, Any]) -> str:
    """Return the canonical JSON text of a space body (sorted keys, fixed separators, no timestamps)."""
    return json.dumps(body, sort_keys=True, separators=(",", ":"))


def render_space(spec: GenieSpaceSpec, graph: TaskGraph, findings: Findings) -> GenieSpaceResource | None:
    """Return the resource for ``spec``, or ``None`` after recording every error in ``findings``."""
    render = _Render(spec, graph, findings)
    render.header()
    permissions = render.permissions()
    body = render.body()
    if render.failed:
        return None
    return GenieSpaceResource(
        key=spec.key,
        title=spec.title,
        warehouse_id=spec.warehouse_id,
        serialized_space=serialize(body),
        description=spec.description,
        parent_path=spec.parent_path,
        targets=spec.targets,
        permissions=permissions,
    )


def load_specs(root: Path | str, files: Iterable[str], findings: Findings) -> list[GenieSpaceSpec]:
    """Import each declared file under ``root`` and return its module-level specs, sorted by key.

    A file outside the project, a file that is missing or fails to import, and a repeated key are findings.
    """
    base = Path(root).resolve()
    found: dict[str, GenieSpaceSpec] = {}
    for number, name in enumerate(files):
        path = (base / name).resolve()
        if not path.is_relative_to(base) or path.suffix != ".py" or not path.is_file():
            findings.error("genie_load", name, "genie_spaces entries are existing .py files inside the project")
            continue
        module_name = f"_bricksmith_genie_{number}"
        module_spec = importlib.util.spec_from_file_location(module_name, path)
        if module_spec is None or module_spec.loader is None:
            findings.error("genie_load", name, "the file cannot be imported")
            continue
        module = importlib.util.module_from_spec(module_spec)
        sys.modules[module_name] = module
        try:
            module_spec.loader.exec_module(module)
        except Exception as error:  # noqa: BLE001 - project code: any failure is a finding, never a crash
            findings.error("genie_load", name, f"importing the file failed: {type(error).__name__}: {error}")
            continue
        finally:
            sys.modules.pop(module_name, None)
        specs = [value for value in vars(module).values() if isinstance(value, GenieSpaceSpec)]
        if not specs:
            findings.error("genie_load", name, "the file defines no GenieSpaceSpec")
        for item in specs:
            if item.key in found and found[item.key] != item:
                findings.error("genie_duplicate", item.key, f"space key declared twice (also in {name})")
            found[item.key] = item
    return [found[key] for key in sorted(found)]
