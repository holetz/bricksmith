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

from bricksmith.dab.model import GenieSpaceResource

if TYPE_CHECKING:
    from collections.abc import Iterable

    from bricksmith.dab.jobs import Findings
    from bricksmith.graph import TaskGraph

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
_ID_LENGTH = 32


@dataclass(frozen=True)
class ColumnConfig:
    """Hints for one column of a source: description, synonyms and the two assistance switches."""

    name: str
    description: str = ""
    synonyms: tuple[str, ...] = ()
    format_assistance: bool = False
    entity_matching: bool = False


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
class ExampleSql:
    """A question with the SQL that answers it."""

    question: str
    sql: str
    usage_guidance: str = ""


@dataclass(frozen=True)
class JoinSpec:
    """A join between two declared sources, each named by its ``task`` id or ``identifier``."""

    left: str
    right: str
    condition: str
    relationship: str = "MANY_TO_ONE"
    comment: str = ""


@dataclass(frozen=True)
class Benchmark:
    """A benchmark question and the SQL whose result is the right answer.

    ``id`` is an optional stable identifier: the rendered id and the stored verdict key derive from it, so rewording
    the question or editing the SQL keeps the benchmark's identity. Without it the id derives from the content.
    """

    question: str
    sql: str
    id: str = ""


@dataclass(frozen=True)
class GenieSpaceSpec:
    """One Genie space.

    ``warehouse_id`` may be a bundle variable reference. ``instructions`` are lines of the space's single text
    instruction. ``functions`` are Unity Catalog function identifiers. ``targets`` limits the deploy targets.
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
    functions: tuple[str, ...] = ()
    sample_questions: tuple[str, ...] = ()
    benchmarks: tuple[Benchmark, ...] = ()
    targets: tuple[str, ...] = ()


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

    def text(self, value: str, what: str) -> list[str]:
        if not value.strip():
            self.fail("genie_empty", f"{what} is empty")
        lines = _lines(value)
        if any(len(line) > MAX_STRING for line in lines):
            self.fail("genie_limit", f"{what} has a line over {MAX_STRING} characters")
        return lines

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

    def sources(self) -> tuple[list[dict[str, Any]], dict[str, str]]:
        tables: dict[str, dict[str, Any]] = {}
        refs: dict[str, str] = {}
        columns_seen: set[tuple[str, str]] = set()
        for source in self.spec.sources:
            identifier = self.resolve(source)
            if not identifier:
                continue
            if identifier in tables:
                self.fail("genie_duplicate", f"table {identifier} is declared twice")
                continue
            refs[source.task or source.identifier] = identifier
            refs.setdefault(identifier, identifier)
            entry: dict[str, Any] = {"identifier": identifier}
            if source.description:
                entry["description"] = self.text(source.description, f"description of {identifier}")
            configs: list[dict[str, Any]] = []
            for column in source.columns:
                if (identifier, column.name) in columns_seen:
                    self.fail("genie_duplicate", f"column {identifier}.{column.name} is configured twice")
                columns_seen.add((identifier, column.name))
                configs.append(self.column(identifier, column))
            if configs:
                entry["column_configs"] = sorted(configs, key=lambda c: c["column_name"])
            tables[identifier] = entry
        return [tables[key] for key in sorted(tables)], refs

    def column(self, identifier: str, column: ColumnConfig) -> dict[str, Any]:
        if not column.name:
            self.fail("genie_empty", f"a column of {identifier} has no name")
        config: dict[str, Any] = {"column_name": column.name}
        if column.description:
            config["description"] = self.text(column.description, f"description of {identifier}.{column.name}")
        synonyms = sorted({item for item in column.synonyms if item})
        for item in synonyms:
            self.text(item, f"a synonym of {identifier}.{column.name}")
        if synonyms:
            config["synonyms"] = synonyms
        if column.format_assistance:
            config["enable_format_assistance"] = True
        if column.entity_matching:
            config["enable_entity_matching"] = True
        return config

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
                "id": self.new_id("join", left, right, join.condition),
                "left": {"identifier": left, "alias": _alias(left)},
                "right": {"identifier": right, "alias": _alias(right)},
                "sql": [
                    "".join(self.text(join.condition, f"join condition {left} -> {right}")),
                    f"--rt=FROM_RELATIONSHIP_TYPE_{join.relationship}--",
                ],
            }
            if join.comment:
                entry["comment"] = self.text(join.comment, f"comment of join {left} -> {right}")
            found.append(entry)
        return sorted(found, key=lambda e: e["id"])

    def instructions(self, refs: dict[str, str]) -> dict[str, Any]:
        body: dict[str, Any] = {}
        if self.spec.instructions:
            content = [line for text in self.spec.instructions for line in self.text(text, "an instruction line")]
            body["text_instructions"] = [{"id": self.new_id("text", *self.spec.instructions), "content": content}]
        examples: list[dict[str, Any]] = []
        for example in self.spec.examples:
            entry: dict[str, Any] = {
                "id": self.new_id("example", example.question, example.sql),
                "question": self.text(example.question, "an example question"),
                "sql": self.text(example.sql, f"the SQL of example {example.question!r}"),
            }
            if example.usage_guidance:
                entry["usage_guidance"] = self.text(example.usage_guidance, "an example's usage guidance")
            examples.append(entry)
        if examples:
            self.check_count("examples", len(examples))
            body["example_question_sqls"] = sorted(examples, key=lambda e: e["id"])
        functions = []
        for identifier in sorted(set(self.spec.functions)):
            if not _IDENTIFIER.fullmatch(identifier):
                self.fail("genie_source", f"function {identifier!r} must be catalog.schema.function")
            functions.append({"id": self.new_id("function", identifier), "identifier": identifier})
        if functions:
            body["sql_functions"] = sorted(functions, key=lambda e: e["id"])
        joins = self.joins(refs)
        if joins:
            body["join_specs"] = joins
        return body

    def benchmark_id(self, item: Benchmark) -> str:
        if not item.id:
            return self.new_id("benchmark", item.question, item.sql)
        if not _BENCHMARK_ID.fullmatch(item.id):
            self.fail("genie_benchmark", f"benchmark id {item.id!r} must match {_BENCHMARK_ID.pattern}")
        return self.new_id("benchmark-id", item.id)

    def questions(self) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        samples = [
            {"id": self.new_id("sample", question), "question": self.text(question, "a sample question")}
            for question in self.spec.sample_questions
        ]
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
        tables, refs = self.sources()
        if not tables:
            self.fail("genie_source", "a space needs at least one table source")
        self.check_count("tables", len(tables))
        samples, benchmarks = self.questions()
        instructions = self.instructions(refs)
        body: dict[str, Any] = {"version": SPACE_VERSION, "data_sources": {"tables": tables}}
        if samples:
            body["config"] = {"sample_questions": samples}
        if instructions:
            body["instructions"] = instructions
        if benchmarks:
            body["benchmarks"] = {"questions": benchmarks}
        return body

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


def serialize(body: dict[str, Any]) -> str:
    """Return the canonical JSON text of a space body (sorted keys, fixed separators, no timestamps)."""
    return json.dumps(body, sort_keys=True, separators=(",", ":"))


def render_space(spec: GenieSpaceSpec, graph: TaskGraph, findings: Findings) -> GenieSpaceResource | None:
    """Return the resource for ``spec``, or ``None`` after recording every error in ``findings``."""
    render = _Render(spec, graph, findings)
    render.header()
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
