"""The consumption SQL reader as it stood on main before spec 499, frozen for the differential test.

The table reader of ``src/bricksmith/tasks/sqltext.py`` and the SQL facts of ``src/bricksmith/consumption/checks.py``
at commit dfe3efd5, reduced to what the verdict needs; only ``noqa`` comments the test lint rules leave unused are
dropped. Never edit the reader below: it is the baseline the new reader is compared with.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable

#: The neutral word standing for a computed part of SQL text (an f-string expression).
DYNAMIC = "__dynamic__"
#: ``{{ref:<name>}}``: a task output, task name or task id that the run replaces with its physical name.
REF_PLACEHOLDER = re.compile(r"\{\{\s*ref:\s*([A-Za-z0-9_.\-\[\]=,]+?)\s*\}\}")
_REF_STAND_IN = "__ref__"

_TOKEN = re.compile(
    r"""
    (?P<comment>--[^\n]*|/\*.*?\*/)
  | (?P<string>'(?:[^']|'')*'|"(?:[^"]|"")*")
  | (?P<quoted>`(?:[^`]|``)*`)
  | (?P<word>[A-Za-z_][A-Za-z0-9_$]*)
  | (?P<punct>[().,;])
  | (?P<other>\S)
    """,
    re.VERBOSE | re.DOTALL,
)
#: Words that are never a table name right after ``FROM`` or ``JOIN``.
_NOT_TABLES = frozenset({"lateral", "values", "unnest", "select", "table", "only", "stream", "final"})
#: Of those, the words that wrap a source in parentheses (``TABLE(...)``, ``STREAM(...)``) rather than build rows.
_WRAPS_SOURCE = frozenset({"table", "stream"})
#: Of those, the words that only prefix the source (``LATERAL x``, ``STREAM x``, ``TABLE x``).
_SOURCE_PREFIXES = frozenset({"lateral", "stream", "table"})
#: What a parenthesised source may start with to be a subquery whose own ``FROM`` the reader follows.
_SUBQUERY_STARTS = frozenset({"select", "with", "values"})
#: Functions whose argument list may contain a ``FROM`` that is not a table source.
_FROM_INSIDE = frozenset({"extract", "trim", "substring", "substr", "overlay", "position"})
#: Keywords that end a ``FROM`` list.
_ENDS_LIST = frozenset(
    {
        "where",
        "group",
        "order",
        "having",
        "union",
        "intersect",
        "except",
        "minus",
        "limit",
        "window",
        "qualify",
        "select",
        "on",
        "using",
        "set",
        "when",
        "pivot",
        "unpivot",
        "lateral",
    }
)
#: A file-format prefix makes ``fmt.`path` `` a path query, not a table.
_PATH_FORMATS = frozenset({"delta", "parquet", "csv", "json", "text", "binaryfile", "orc", "avro", "xml"})
#: ``ON`` and ``USING`` close a ``JOIN`` source but leave the list open for a comma-joined source after the condition.
_JOIN_CONDITION = frozenset({"on", "using"})
#: Words after which a ``WITH`` list is over and its statement body starts.
_WITH_ENDS = frozenset({"select", "values", "table", "insert", "from", "update", "delete", "merge"})
#: Words after which ``TABLE name`` begins a statement: set operators and their ``ALL``/``DISTINCT``/``BY NAME`` forms.
_SET_WORDS = frozenset({"union", "intersect", "except", "minus", "all", "distinct", "name"})
_STRING_MASK = "''"
_BOUNDARY = frozenset(
    {*_ENDS_LIST, "join", "inner", "left", "right", "full", "cross", "natural", "semi", "anti", "outer", "tablesample"}
)


def _tokens(sql: str) -> list[tuple[str, str]]:
    result: list[tuple[str, str]] = []
    for match in _TOKEN.finditer(sql):
        kind = str(match.lastgroup)
        if kind == "comment":
            continue
        text = match.group()
        result.append(("string", _STRING_MASK) if kind == "string" else (kind, text))
    return result


def _identifier(kind: str, text: str) -> str:
    return text[1:-1].replace("``", "`") if kind == "quoted" else text


def _definition(tokens: list[tuple[str, str]], at: int, *, listing: bool) -> tuple[str, bool] | None:
    """Return ``(name, recursive)`` when the ``(`` at ``at`` opens a CTE body, else ``None``."""
    if not listing or at < 2 or tokens[at - 1][0] != "word" or tokens[at - 1][1].lower() != "as":
        return None
    end = at - 2
    if tokens[end] == ("punct", ")"):  # a column list: ``name (a, b) AS (``
        while end >= 0 and tokens[end] != ("punct", "("):
            end -= 1
        end -= 1
    if end < 1 or tokens[end][0] not in {"word", "quoted"}:
        return None
    before = tokens[end - 1]
    recursive = before[0] == "word" and before[1].lower() == "recursive"
    if before == ("punct", ",") or recursive or (before[0] == "word" and before[1].lower() == "with"):
        return _identifier(*tokens[end]).lower(), recursive
    return None


def _visible(tokens: list[tuple[str, str]]) -> list[frozenset[str]]:
    """Return, per token, the CTE names visible there.

    A name is visible from the end of its definition (from its start for ``RECURSIVE``) to the close of the
    parenthesis level, or the ``;``, that holds its ``WITH``. A ``WITH`` that is not recognised hides nothing.
    """
    result: list[frozenset[str]] = []
    names: list[frozenset[str]] = [frozenset()]
    closing: list[str | None] = [None]
    listing: list[bool] = [False]
    for index, (kind, text) in enumerate(tokens):
        result.append(names[-1])
        lowered = text.lower() if kind == "word" else ""
        if kind == "punct" and text == "(":
            found = _definition(tokens, index, listing=listing[-1])
            names.append(names[-1] | {found[0]} if found and found[1] else names[-1])
            closing.append(found[0] if found else None)
            listing.append(False)
        elif kind == "punct" and text == ")" and len(names) > 1:
            names.pop()
            listing.pop()
            name = closing.pop()
            if name:
                names[-1] = names[-1] | {name}
        elif kind == "punct" and text == ";":
            names[-1] = frozenset()
            listing[-1] = False
        elif lowered == "with":
            listing[-1] = True
        elif lowered in _WITH_ENDS:
            listing[-1] = False
    return result


class _Reader:
    def __init__(self, tokens: list[tuple[str, str]]) -> None:
        self.tokens = tokens
        self.visible = _visible(tokens)
        self.at = 0
        self.found: list[str] = []
        self.opaque: list[str] = []

    def peek(self, offset: int = 0) -> tuple[str, str] | None:
        index = self.at + offset
        return self.tokens[index] if index < len(self.tokens) else None

    def word(self, offset: int = 0) -> str:
        token = self.peek(offset)
        return token[1].lower() if token and token[0] == "word" else ""

    def name(self) -> str | None:
        """Read ``a.b.c`` (each part a word or a backtick identifier); ``None`` when no name starts here."""
        parts: list[str] = []
        while True:
            token = self.peek()
            if token is None or token[0] not in {"word", "quoted"}:
                return None if not parts else ".".join(parts)
            parts.append(_identifier(*token))
            self.at += 1
            dot, after = self.peek(), self.peek(1)
            if dot == ("punct", ".") and after is not None and after[0] in {"word", "quoted"}:
                self.at += 1
                continue
            return ".".join(parts)

    def parenthesised(self) -> bool:
        """Record a ``(`` source as opaque unless it is a subquery: ``(SELECT``, ``(WITH`` or ``(VALUES``."""
        following = self.peek(1)
        if not (following and following[0] == "word" and following[1].lower() in _SUBQUERY_STARTS):
            self.opaque.append("(...)")
        return False

    def not_a_table(self, text: str) -> bool:
        """Handle a word that is no table name: wrappers and prefixes lead to a source, the rest build rows."""
        if self.word() in _WRAPS_SOURCE and self.peek(1) == ("punct", "("):
            self.opaque.append(f"{text}(...)")
        elif self.word() in _SOURCE_PREFIXES:
            self.at += 1  # ``LATERAL``, ``STREAM name``, ``TABLE name``: the source follows
            return self.table()
        return False

    def table(self) -> bool:
        """Read one table source and its alias; ``True`` when a table name was recorded."""
        token = self.peek()
        if token == ("punct", "("):
            return self.parenthesised()
        if token is None:
            return False
        if token[0] not in {"word", "quoted"}:
            self.opaque.append(token[1])  # a source the reader does not recognise is never a dropped read
            return False
        if self.word() in _NOT_TABLES:
            return self.not_a_table(token[1])
        start = self.at
        name = self.name() or ""
        if self.peek() == ("punct", "("):
            self.opaque.append(f"{name}(...)")
            return False  # a table function, not a table
        parts = name.split(".")
        opaque = DYNAMIC in parts or (len(parts) == 2 and parts[0].lower() in _PATH_FORMATS)
        keep = not opaque and not (len(parts) == 1 and name.lower() in self.visible[start])
        if keep:
            self.found.append(name)
        elif opaque:
            self.opaque.append(name)
        if self.word() == "as":
            self.at += 1
            self.name()
        else:
            following = self.peek()
            if following and following[0] in {"word", "quoted"} and self.word() not in _BOUNDARY:
                self.name()
        return keep

    def _starts_query(self) -> bool:
        """Tell whether the ``TABLE`` word just read begins a statement rather than follows ``FROM``."""
        before = self.tokens[self.at - 2] if self.at >= 2 else None
        if before is None or before in {("punct", "("), ("punct", ";")}:
            return True
        return before[0] == "word" and before[1].lower() in _SET_WORDS

    def read(self) -> list[str]:
        callers: list[str] = []
        listing: list[bool] = [False]
        joined: list[bool] = [False]  # the clause after ``JOIN``: its ``ON``/``USING`` keeps a following comma a source
        previous = ""
        while self.at < len(self.tokens):
            kind, text = self.tokens[self.at]
            lowered = text.lower() if kind == "word" else ""
            self.at += 1
            if kind == "punct" and text == "(":
                callers.append(previous)
                listing.append(False)
                joined.append(False)
            elif kind == "punct" and text == ")":
                if callers:
                    callers.pop()
                    listing.pop()
                    joined.pop()
            elif kind == "punct" and text == "," and listing[-1]:
                self.table()
            elif lowered in _ENDS_LIST and not (listing[-1] and self.peek() == ("punct", ",")):
                listing[-1] = joined[-1] and lowered in _JOIN_CONDITION
                joined[-1] = listing[-1]
            elif lowered == "table" and self._starts_query():
                self.table()  # ``TABLE name`` as a statement: ``IN (TABLE name)``
            elif lowered in {"from", "join"}:
                inside = callers and callers[-1] in _FROM_INSIDE
                if not inside and previous != "distinct":
                    self.table()
                    listing[-1] = True  # ``FROM a, b`` and ``JOIN a ON ..., b`` both list sources
                    joined[-1] = lowered == "join"
            previous = lowered if kind == "word" else ""
        return self.found


def table_references(sql: str) -> tuple[str, ...]:
    """Return the table names ``sql`` reads, in order of first appearance and without duplicates.

    A name keeps its dots (``catalog.schema.table``) with identifier quotes removed. Comments, string
    literals, CTE names, table functions, path queries and names built at run time (``DYNAMIC``) are
    left out. A ``{{ref:...}}`` placeholder in table position is not a table name; use
    :func:`placeholders` for those.
    """
    names = _read(sql).found
    return tuple(dict.fromkeys(name for name in names if not _is_stand_in(name)))


def opaque_sources(sql: str) -> tuple[str, ...]:
    """Return the sources after ``FROM`` or ``JOIN`` that are not table names, without duplicates.

    These are reads :func:`table_references` leaves out because their target is not written as a
    name: a table function (``read_files(...)``, ``IDENTIFIER(...)``, shown as ``name(...)``),
    ``TABLE(...)`` or ``STREAM(...)``, a path query (``delta./path``) and a name built at run time
    (``DYNAMIC``). A ``{{ref:...}}`` placeholder is neither a table name nor opaque.
    """
    return tuple(dict.fromkeys(_read(sql).opaque))


def _read(sql: str) -> _Reader:
    text = REF_PLACEHOLDER.sub(_REF_STAND_IN, sql)
    reader = _Reader(_tokens(text))
    reader.read()
    return reader


def _is_stand_in(name: str) -> bool:
    return name == _REF_STAND_IN


def placeholders(sql: str) -> tuple[str, ...]:
    """Return the ``{{ref:<name>}}`` names in ``sql``, in order of first appearance and without duplicates."""
    return tuple(dict.fromkeys(match.group(1) for match in REF_PLACEHOLDER.finditer(sql)))


def substitute_placeholders(sql: str, resolve: Callable[[str], str]) -> str:
    """Replace every ``{{ref:<name>}}`` with ``resolve(name)``; text without placeholders is returned as is."""
    return REF_PLACEHOLDER.sub(lambda match: resolve(match.group(1)), sql)


# --- The verdict of ``consumption/checks.py`` at dfe3efd5, for one dataset query. ---

_PLACEHOLDER = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_.]*)\s*\}\}")
_IDENTIFIER = re.compile(
    r"\bIDENTIFIER\s*\(\s*'([A-Za-z0-9_.`]+)'\s*\)|--[^\n]*|/\*.*?\*/|'(?:[^']|'')*'|\"(?:[^\"]|\"\")*\"",
    re.IGNORECASE | re.DOTALL,
)
_MASKED = re.compile(r"--[^\n]*|/\*.*?\*/|'(?:[^']|'')*'|\"(?:[^\"]|\"\")*\"|`(?:[^`]|``)*`", re.DOTALL)
_JOIN = re.compile(r"\b(?:JOIN|UNION|INTERSECT|EXCEPT)\b", re.IGNORECASE)
_AGGREGATION = re.compile(
    r"\bGROUP\s+BY\b|\bHAVING\b|\bOVER\s*\(|"
    r"\b(?:SUM|COUNT|AVG|MIN|MAX|MEAN|STDDEV\w*|VAR_\w+|VARIANCE|COLLECT_LIST|COLLECT_SET|MEDIAN|"
    r"PERCENTILE\w*|APPROX_\w+|ARRAY_AGG|STRING_AGG|ANY_VALUE)\s*\(",
    re.IGNORECASE,
)


def _in_scope(table: str, scopes: tuple[str, ...]) -> bool:
    name = table.lower()
    return any(name == scope.lower() or name.startswith(scope.lower() + ".") for scope in scopes)


def verdict(sql: str, scopes: tuple[str, ...]) -> str:
    """Return the verdict ``check_consumer`` gave one dataset query before spec 499."""
    plain = REF_PLACEHOLDER.sub(lambda match: match.group(1), sql)
    plain = _PLACEHOLDER.sub(lambda match: match.group(1), plain)
    plain = _IDENTIFIER.sub(lambda match: match.group(1) or match.group(), plain)
    masked = _MASKED.sub(" ", plain)
    tables = table_references(plain)
    unresolved = opaque_sources(plain) or (() if tables else ("no table",))
    joins = bool(_JOIN.search(masked)) or len(tables) > 1
    if any(not _in_scope(table, scopes) for table in tables) or joins or _AGGREGATION.search(masked):
        return "failed"
    return "not_verified" if unresolved else "passed"
