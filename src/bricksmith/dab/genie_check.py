"""Offline checks of a Genie agent's SQL and benchmarks, before anything is deployed.

The SQL checks read a rendered ``serialized_space`` body, so every source carries its physical name for the target:
each example and benchmark statement must parse as one query and read only the space's own sources, and with a column
snapshot its qualified column references must exist. The benchmark lint reads the declaration itself, so it also sees
a space the renderer refused. Every finding has a stable ``genie_check_*`` code.

The offline checks are standard library only: tables are read with
:func:`bricksmith.tasks.sqltext.table_references`, never guessed. :func:`explain_sql` is the one opt-in workspace
call: ``EXPLAIN`` on a warehouse, through an :class:`Explainer` port (the SDK is loaded only by :func:`connect`).
"""

from __future__ import annotations

import json
import re
from collections import defaultdict
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final, Protocol

from bricksmith.dab.genie import MAX_BENCHMARKS
from bricksmith.errors import UsageError, ValidationError
from bricksmith.tasks.sqltext import table_references

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

    from bricksmith.context import ExecutionContext
    from bricksmith.dab.genie import GenieSpaceSpec
    from bricksmith.dab.jobs import Findings

#: The fewest distinct benchmark questions, and the phrasings each question should have.
MIN_QUESTIONS: Final = 5
MIN_PHRASINGS: Final = 2
MAX_PHRASINGS: Final = 4

PARSE: Final = "genie_check_sql_parse"
UNKNOWN_TABLE: Final = "genie_check_unknown_table"
UNKNOWN_COLUMN: Final = "genie_check_unknown_column"
EXPLAIN: Final = "genie_check_explain"
BENCHMARK_LIMIT: Final = "genie_check_benchmark_limit"
BENCHMARK_FEW: Final = "genie_check_benchmark_few"
BENCHMARK_PHRASINGS: Final = "genie_check_benchmark_phrasings"
BENCHMARK_REVIEW: Final = "genie_check_benchmark_review"

_TOKEN = re.compile(
    r"""
    (?P<comment>--[^\n]*|/\*.*?\*/)
  | (?P<string>'(?:[^'\\]|\\.|'')*'|"(?:[^"\\]|\\.|"")*")
  | (?P<quoted>`(?:[^`]|``)*`)
  | (?P<word>[A-Za-z_][A-Za-z0-9_$]*)
  | (?P<punct>[().,;])
  | (?P<open>/\*|['"`])
  | (?P<other>\S)
    """,
    re.VERBOSE | re.DOTALL,
)
_QUERY_STARTS = frozenset({"select", "with", "values", "table"})
#: Words that end a table name in ``FROM``/``JOIN`` position instead of being its alias.
_NOT_ALIAS = frozenset(
    {
        "where", "group", "order", "having", "union", "intersect", "except", "limit", "window", "qualify", "on",
        "using", "join", "inner", "left", "right", "full", "cross", "natural", "semi", "anti", "outer", "lateral",
        "pivot", "unpivot", "tablesample", "select", "as",
    }
)  # fmt: skip
_VOLATILE = re.compile(r"\b(current_date|current_timestamp|now|rand|random|uuid)\b", re.IGNORECASE)


@dataclass(frozen=True)
class SqlBlock:
    """One SQL statement of a rendered space: where it is, its text and its parameters' first default values."""

    where: str
    sql: str
    parameters: tuple[tuple[str, str | None], ...] = ()


def _tokens(sql: str) -> list[tuple[str, str]]:
    return [(str(match.lastgroup), match.group()) for match in _TOKEN.finditer(sql) if match.lastgroup != "comment"]


def _identifier(kind: str, text: str) -> str:
    return text[1:-1].replace("``", "`") if kind == "quoted" else text


def _text(value: Any) -> str:  # noqa: ANN401 - a rendered body field: a list of lines or a string
    return "".join(value) if isinstance(value, list) else str(value or "")


def sql_blocks(body: Mapping[str, Any]) -> list[SqlBlock]:
    """Return every example and benchmark statement of a rendered body, in body order."""
    found: list[SqlBlock] = []
    for example in body.get("instructions", {}).get("example_question_sqls", []):
        parameters = tuple(
            (str(item["name"]), next(iter(item.get("default_value", {}).get("values", [])), None))
            for item in example.get("parameters", [])
        )
        found.append(
            SqlBlock(f"example {_text(example.get('question')).strip()!r}", _text(example.get("sql")), parameters)
        )
    for benchmark in body.get("benchmarks", {}).get("questions", []):
        question = _text(benchmark.get("question")).strip()
        found += [
            SqlBlock(f"benchmark {question!r}", _text(answer.get("content")))
            for answer in benchmark.get("answer", [])
            if answer.get("format", "SQL") == "SQL"
        ]
    return found


def sources(body: Mapping[str, Any]) -> frozenset[str]:
    """Return the lower-cased identifiers of the body's table and metric view sources."""
    data = body.get("data_sources", {})
    return frozenset(
        str(item["identifier"]).lower() for kind in ("tables", "metric_views") for item in data.get(kind, [])
    )


def _statements(tokens: list[tuple[str, str]]) -> list[list[tuple[str, str]]] | str:
    """Split ``tokens`` on top-level ``;`` into non-empty statements, or return why the parentheses do not balance."""
    depth = 0
    statements: list[list[tuple[str, str]]] = [[]]
    for kind, text in tokens:
        if (kind, text) == ("punct", "("):
            depth += 1
        elif (kind, text) == ("punct", ")"):
            depth -= 1
            if depth < 0:
                return "a closing parenthesis has no opening one"
        if (kind, text) == ("punct", ";") and depth == 0:
            statements.append([])
        else:
            statements[-1].append((kind, text))
    if depth:
        return f"{depth} parenthesis(es) are never closed"
    return [item for item in statements if item]


def parse_problem(sql: str) -> str:
    """Return why ``sql`` is not one well-formed query, or an empty string when it is."""
    tokens = _tokens(sql)
    opened = next((text for kind, text in tokens if kind == "open"), "")
    if opened:
        return f"an unterminated {'comment' if opened == '/*' else 'string or quoted identifier'} ({opened})"
    statements = _statements(tokens)
    if isinstance(statements, str):
        return statements
    if not statements:
        return "the SQL is empty"
    if len(statements) > 1:
        return f"it holds {len(statements)} statements; Genie runs one query"
    first = next((text.lower() for kind, text in statements[0] if (kind, text) != ("punct", "(")), "")
    if first not in _QUERY_STARTS:
        return f"it starts with {first or '('!r}, not a query (SELECT, WITH, VALUES or TABLE)"
    return ""


def _name(tokens: list[tuple[str, str]], at: int) -> tuple[str, int]:
    """Read ``a.b.c`` at ``at``; return the name and the index after it (an empty name when none starts there)."""
    parts: list[str] = []
    while at < len(tokens) and tokens[at][0] in {"word", "quoted"}:
        parts.append(_identifier(*tokens[at]))
        at += 1
        if at + 1 < len(tokens) and tokens[at] == ("punct", ".") and tokens[at + 1][0] in {"word", "quoted"}:
            at += 1
            continue
        break
    return ".".join(parts), at


def aliases(sql: str) -> dict[str, str]:
    """Return lower-cased alias -> lower-cased table for ``FROM``/``JOIN <table> [AS] <alias>`` in ``sql``.

    A table's last name part is an alias of it too, so ``orders.id`` resolves against ``main.sales.orders``.
    """
    tokens = _tokens(sql)
    found: dict[str, str] = {}
    for at, (kind, text) in enumerate(tokens):
        if kind != "word" or text.lower() not in {"from", "join"}:
            continue
        table, after = _name(tokens, at + 1)
        if not table or (after < len(tokens) and tokens[after] == ("punct", "(")):
            continue
        table = table.lower()
        found.setdefault(table.rsplit(".", 1)[-1], table)
        if after < len(tokens) and tokens[after][0] == "word" and tokens[after][1].lower() == "as":
            after += 1
        if after < len(tokens) and tokens[after][0] in {"word", "quoted"}:
            alias = _identifier(*tokens[after]).lower()
            if alias not in _NOT_ALIAS:
                found[alias] = table
    return found


def column_references(sql: str) -> list[tuple[str, str]]:
    """Return every two-part ``qualifier.column`` reference of ``sql``, lower-cased, in order.

    A longer dotted name (a table) and a qualified function call are not column references.
    """
    tokens = _tokens(sql)
    found: list[tuple[str, str]] = []
    at = 0
    while at < len(tokens):
        if tokens[at][0] not in {"word", "quoted"} or (at and tokens[at - 1] == ("punct", ".")):
            at += 1
            continue
        start = at
        name, at = _name(tokens, at)
        parts = name.split(".")
        called = at < len(tokens) and tokens[at] == ("punct", "(")
        if len(parts) == 2 and not called:  # noqa: PLR2004 - qualifier.column
            found.append((parts[0].lower(), parts[1].lower()))
        at = max(at, start + 1)
    return found


def check_sql(
    key: str, body: Mapping[str, Any], findings: Findings, columns: Mapping[str, frozenset[str]] | None = None
) -> None:
    """Record the parse, unknown-table and (with ``columns``) unknown-column findings of one rendered space."""
    known = sources(body)
    for block in sql_blocks(body):
        problem = parse_problem(block.sql)
        if problem:
            findings.error(PARSE, key, f"the SQL of {block.where} does not parse: {problem}")
            continue
        for table in table_references(block.sql):
            if table.lower() not in known:
                findings.error(
                    UNKNOWN_TABLE,
                    key,
                    f"the SQL of {block.where} reads {table}, which is not a source of the space "
                    f"(sources: {', '.join(sorted(known)) or 'none'})",
                )
        if columns:
            _check_columns(key, block, columns, findings)


def _check_columns(key: str, block: SqlBlock, columns: Mapping[str, frozenset[str]], findings: Findings) -> None:
    named = aliases(block.sql)
    reported: set[tuple[str, str]] = set()
    for qualifier, column in column_references(block.sql):
        table = named.get(qualifier)
        if table is None or table not in columns or column in columns[table] or (table, column) in reported:
            continue
        reported.add((table, column))
        findings.error(
            UNKNOWN_COLUMN,
            key,
            f"the SQL of {block.where} reads {qualifier}.{column}: {table} has no column {column!r}",
        )


class Explainer(Protocol):
    """Plans one statement on a warehouse without running it for results."""

    def explain(self, sql: str, parameters: Mapping[str, str | None]) -> str | None:
        """Return why ``EXPLAIN <sql>`` failed, or ``None`` when the warehouse planned it."""
        ...


def explain_sql(key: str, body: Mapping[str, Any], explainer: Explainer, findings: Findings) -> int:
    """Record a ``genie_check_explain`` finding for every statement the warehouse cannot plan; return how many ran.

    A statement that does not parse offline is left to :func:`check_sql` and never sent.
    """
    ran = 0
    for block in sql_blocks(body):
        if parse_problem(block.sql):
            continue
        ran += 1
        problem = explainer.explain(block.sql.strip().rstrip(";"), dict(block.parameters))
        if problem:
            findings.error(EXPLAIN, key, f"the warehouse cannot plan the SQL of {block.where}: {problem}")
    return ran


#: Markers of a plan that the warehouse returned instead of failing the ``EXPLAIN`` statement.
_PLAN_ERRORS = ("Error occurred during query planning", "AnalysisException")


class SqlExplainer:
    """:class:`Explainer` over a statement runner (``run(statement, params) -> rows``); its errors become findings."""

    def __init__(self, runner: Any) -> None:  # noqa: ANN401 - a SqlRunner or a fake
        """Keep the runner that executes ``EXPLAIN`` on the warehouse."""
        self.runner = runner

    def explain(self, sql: str, parameters: Mapping[str, str | None]) -> str | None:
        """Return the warehouse's error for ``EXPLAIN <sql>``, from a failed statement or an error plan."""
        try:
            rows = self.runner.run(f"EXPLAIN {sql}", parameters)
        except ValidationError as error:
            return error.message
        plan = "\n".join(str(value) for row in rows for value in row.values())
        marker = next((item for item in _PLAN_ERRORS if item in plan), "")
        return " ".join(plan[plan.index(marker) :].split()) if marker else None


def connect(context: ExecutionContext, warehouse_id: str) -> Explainer:
    """Build the SDK-backed explainer for ``context`` on ``warehouse_id`` (the ``sdk`` extra is imported here)."""
    from bricksmith.clients import Clients  # noqa: PLC0415 - heavy integration loaded where used
    from bricksmith.monitor.stability.sql import SqlRunner  # noqa: PLC0415

    return SqlExplainer(SqlRunner(Clients(context).workspace(), warehouse_id, timeout_seconds=300))


def read_columns(path: Path) -> dict[str, frozenset[str]]:
    """Read a column snapshot: a JSON object of three-part table identifier -> list of column names."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        msg = f"cannot read the column snapshot {path}: {error}"
        raise UsageError(msg) from error
    if not isinstance(data, dict) or not all(
        isinstance(names, list) and all(isinstance(name, str) for name in names) for names in data.values()
    ):
        msg = f"the column snapshot {path} must be a JSON object of table identifier -> list of column names"
        raise UsageError(msg)
    return {str(table).lower(): frozenset(name.lower() for name in names) for table, names in data.items()}


def normalize(sql: str) -> str:
    """Return ``sql`` without comments, whitespace collapsed, trailing ``;`` dropped, case folded outside strings."""
    words = [text if kind == "string" else text.lower() for kind, text in _tokens(sql)]
    while words and words[-1] == ";":
        words.pop()
    return " ".join(words)


def _masked(sql: str) -> str:
    return " ".join(text for kind, text in _tokens(sql) if kind != "string")


def lint_benchmarks(spec: GenieSpaceSpec, findings: Findings) -> None:
    """Record the benchmark findings of one declaration: count, coverage, phrasings and ground truth."""
    benchmarks = spec.benchmarks
    if len(benchmarks) > MAX_BENCHMARKS:
        findings.error(
            BENCHMARK_LIMIT, spec.key, f"{len(benchmarks)} benchmark phrasings; the limit is {MAX_BENCHMARKS}"
        )
    groups: dict[str, list[str]] = defaultdict(list)
    for item in benchmarks:
        if not item.sql.strip():
            findings.warning(
                BENCHMARK_REVIEW,
                spec.key,
                f"benchmark {item.question!r} has no ground truth SQL; it needs manual review",
            )
            continue
        volatile = _VOLATILE.search(_masked(item.sql))
        if volatile:
            findings.warning(
                BENCHMARK_REVIEW,
                spec.key,
                f"the ground truth of benchmark {item.question!r} uses {volatile.group(1).lower()}, so its result "
                "changes between runs; it needs manual review",
            )
        groups[normalize(item.sql)].append(item.question)
    if len(groups) < MIN_QUESTIONS:
        findings.warning(
            BENCHMARK_FEW,
            spec.key,
            f"{len(groups)} distinct benchmark question(s); declare at least {MIN_QUESTIONS} "
            "(phrasings of one question share its SQL)",
        )
    for questions in groups.values():
        if not MIN_PHRASINGS <= len(questions) <= MAX_PHRASINGS:
            findings.warning(
                BENCHMARK_PHRASINGS,
                spec.key,
                f"benchmark question {questions[0]!r} has {len(questions)} phrasing(s); "
                f"declare {MIN_PHRASINGS} to {MAX_PHRASINGS} that share its SQL",
            )
