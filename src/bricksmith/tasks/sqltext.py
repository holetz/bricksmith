"""Read table references and logical-name placeholders from SQL text.

Standard library only. This is a tokenizer-level reader, not a SQL parser: it finds the names that
follow ``FROM`` and ``JOIN`` (and the comma-separated tables of a ``FROM`` list), after dropping
comments and string literals. A CTE name hides a table only where the CTE is visible. What it cannot
follow is reported as an opaque source, never dropped.

The tokenizer follows the documented Databricks SQL lexical rules (``STRING`` type, Literals): a string
literal is delimited by ``'`` or ``"``, a backslash escapes the next character, and an ``r``/``R`` prefix makes a
raw literal with no escapes; an unclosed bracketed comment is an error (``UNCLOSED_BRACKETED_COMMENT``). Nesting
of bracketed comments is not documented: it is read nested and reported by :func:`unrecognised_text`.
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

_WORD = re.compile(r"[A-Za-z_][A-Za-z0-9_$]*")
_PUNCT = frozenset("().,;")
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


def _bracketed_end(sql: str, start: int) -> tuple[int | None, bool]:
    """Return the end of the bracketed comment at ``start`` (``None`` when unclosed) and whether it nests."""
    depth, at, nested = 0, start, False
    while at < len(sql):
        if sql.startswith("/*", at):
            depth += 1
            nested = nested or depth > 1
            at += 2
        elif sql.startswith("*/", at):
            depth -= 1
            at += 2
            if depth == 0:
                return at, nested
        else:
            at += 1
    return None, nested


def _literal_end(sql: str, start: int, closing: str, *, escapes: bool) -> int | None:
    """Return the end of the literal whose body starts at ``start``, ``None`` when it is never closed."""
    at = start
    while at < len(sql):
        if escapes and sql[at] == "\\":
            at += 2
        elif sql[at] == closing:
            if closing == "`" and sql.startswith("``", at):
                at += 2
                continue
            return at + 1
        else:
            at += 1
    return None


def _lex(sql: str) -> tuple[list[tuple[str, str, int, int]], list[str]]:
    """Split ``sql`` into ``(kind, text, start, end)`` lexemes, comments included, and the lexemes it cannot close."""
    lexemes: list[tuple[str, str, int, int]] = []
    problems: list[str] = []
    at = 0
    while at < len(sql):
        char = sql[at]
        if char.isspace():
            at += 1
            continue
        raw = char in "rR" and sql[at + 1 : at + 2] in {"'", '"'}
        if sql.startswith("--", at):
            end = sql.find("\n", at)
            kind, end = "comment", len(sql) if end < 0 else end
        elif sql.startswith("/*", at):
            closed, nested = _bracketed_end(sql, at)
            if closed is None:
                problems.append(f"unterminated comment {sql[at : at + 20]!r}")
            elif nested:
                problems.append(f"nested comment {sql[at:closed][:40]!r}")
            kind, end = "comment", len(sql) if closed is None else closed
        elif char in {"'", '"', "`"} or raw:
            quote = sql[at + 1] if raw else char
            closed = _literal_end(sql, at + (2 if raw else 1), quote, escapes=quote != "`" and not raw)
            kind = "quoted" if quote == "`" else "string"
            if closed is None:
                what = "quoted identifier" if kind == "quoted" else "string"
                problems.append(f"unterminated {what} {sql[at : at + 20]!r}")
            end = len(sql) if closed is None else closed
        elif match := _WORD.match(sql, at):
            kind, end = "word", match.end()
        else:
            kind, end = ("punct" if char in _PUNCT else "other"), at + 1
        lexemes.append((kind, sql[at:end], at, end))
        at = end
    return lexemes, problems


def _tokens(lexemes: list[tuple[str, str, int, int]]) -> list[tuple[str, str]]:
    return [
        ("string", _STRING_MASK) if kind == "string" else (kind, text)
        for kind, text, _, _ in lexemes
        if kind != "comment"
    ]


def mask_literals(sql: str) -> str:
    """Return ``sql`` with each comment, string literal and quoted identifier replaced by one space."""
    parts: list[str] = []
    last = 0
    for kind, _, start, end in _lex(sql)[0]:
        if kind in {"comment", "string", "quoted"}:
            parts += [sql[last:start], " "]
            last = end
    return "".join([*parts, sql[last:]])


_LITERAL_NAME = re.compile(r"'([A-Za-z0-9_.`]+)'")


def resolve_identifiers(sql: str) -> str:
    """Replace each ``IDENTIFIER('<name>')`` written in code (not in a literal or comment) with ``<name>``."""
    lexemes = [lexeme for lexeme in _lex(sql)[0] if lexeme[0] != "comment"]
    parts: list[str] = []
    last = 0
    for index in range(len(lexemes) - 3):
        word, opening, literal, closing = lexemes[index : index + 4]
        name = _LITERAL_NAME.fullmatch(literal[1])
        if (
            word[0] == "word"
            and word[1].lower() == "identifier"
            and opening[1] == "("
            and literal[0] == "string"
            and name
            and closing[1] == ")"
            and word[2] >= last
        ):
            parts += [sql[last : word[2]], name.group(1)]
            last = closing[3]
    return "".join([*parts, sql[last:]])


def _identifier(kind: str, text: str) -> str:
    return text[1:-1].replace("``", "`") if kind == "quoted" else text


def _definition(tokens: list[tuple[str, str]], at: int, *, listing: bool) -> tuple[str, bool] | None:
    """Return ``(name, recursive)`` when the ``(`` at ``at`` opens a CTE body, else ``None``."""
    if not listing or at < 2 or tokens[at - 1][0] != "word" or tokens[at - 1][1].lower() != "as":  # noqa: PLR2004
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
        self.unrecognised: list[str] = []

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
        opaque = DYNAMIC in parts or (len(parts) == 2 and parts[0].lower() in _PATH_FORMATS)  # noqa: PLR2004 - fmt.`path`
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
        before = self.tokens[self.at - 2] if self.at >= 2 else None  # noqa: PLR2004 - the token before ``TABLE``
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


def unrecognised_text(sql: str) -> tuple[str, ...]:
    """Return each piece of ``sql`` the reader cannot account for, without duplicates.

    A table check passes only SQL whose every lexeme and source the reader recognises; each piece named here
    (an unterminated or nested comment, an unterminated literal) leaves the read not verified.
    """
    return tuple(dict.fromkeys(_read(sql).unrecognised))


def _read(sql: str) -> _Reader:
    text = REF_PLACEHOLDER.sub(_REF_STAND_IN, sql)
    lexemes, problems = _lex(text)
    reader = _Reader(_tokens(lexemes))
    reader.unrecognised += problems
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
