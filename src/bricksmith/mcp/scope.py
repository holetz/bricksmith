"""The execution slice of the MCP server: which rows of a declared table the data tools may read.

The slice is the project's ``[slice]`` declaration (:mod:`bricksmith.slicing`) with a selection from ``--slice``, else
``BRICKSMITH_SLICE``, else the target's default. It is resolved on first use, so ``initialize`` and ``tools/list`` stay
offline, and a project that declares a slice but gives no selection fails the tools that read rows, never reads
everything. :meth:`Scope.source` is the one way the table tools read a table; :meth:`Scope.refuse` is the fail-closed
check of the free-SQL ``query`` tool.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple

from bricksmith.context import ExecutionContext
from bricksmith.errors import BricksmithError, ValidationError
from bricksmith.mcp.sqlguard import block_comment_close, line_comment_end
from bricksmith.storage.sql import literal, quote

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from bricksmith.slicing import ExecutionSlice

#: A plain ``[catalog.][schema.]name``; the only table names a data tool puts into statement text.
TABLE = re.compile(r"^[A-Za-z0-9_]+(\.[A-Za-z0-9_]+){0,2}$")
#: A plain column name.
COLUMN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
#: SQL comments: blocks and lines.
_COMMENT = re.compile(r"/\*.*?\*/|--[^\n]*", re.DOTALL)
#: A line comment per the Spark lexer: it ends at ``\r`` or ``\n`` and continues over a backslash-newline.
_SPARK_COMMENT = re.compile(r"--(?:\\\n|[^\r\n])*")
#: SQL comments with line comments read per the Spark lexer; a further reading beside ``_COMMENT``.
_SPARK_COMMENTS = re.compile(r"/\*.*?\*/|--(?:\\\n|[^\r\n])*", re.DOTALL)
#: Whitespace around a dot of a qualified name.
_DOT = re.compile(r"\s*\.\s*")
#: Identifier chains in normalized SQL: plain words, and words with hyphens as a back-quoted name may carry.
_CHAINS = (re.compile(r"(?<![\w.])\w+(?:\.\w+)*"), re.compile(r"(?<![\w.-])[\w-]+(?:\.[\w-]+)*"))
#: A run of word characters: a bare identifier, a keyword or a number.
_WORD = re.compile(r"\w+")
#: Calls that name a relation dynamically, refused outright under a narrowing slice; any ``read_*`` call is one too.
_DYNAMIC = frozenset({"identifier", "table_changes", "cloud_files"})
#: Functions whose ``FROM`` is part of an expression, not a relation clause.
_FROM_FUNCTIONS = frozenset({"extract", "trim", "substring", "substr", "overlay"})
#: Keywords that end a ``FROM`` list at their depth.
_CLAUSES = frozenset({
    "where", "group", "having", "order", "limit", "qualify", "window", "union", "intersect", "except", "minus",
    "cluster", "distribute", "sort", "offset", "select", "with",
})  # fmt: skip
#: A table name has at most catalog, schema and name.
_PARTS = 3
#: How deep literals, comments and quoted identifiers are read inside one another before the statement is refused.
_NESTING = 12


class _Token(NamedTuple):
    """One lexed piece of a statement: ``word``, ``ident`` (quoted identifier), ``text``, ``comment`` or ``punct``."""

    kind: str
    value: str
    start: int
    end: int


def _refused(reason: str) -> ValidationError:
    return ValidationError(
        f"query refused: {reason}; free SQL cannot be narrowed to the slice, so read sliced tables with table_profile, "
        "table_compare or table_export"
    )


def _quoted(statement: str, i: int, *, raw: bool, strict: bool) -> tuple[str, int]:
    """Return the content of the quoted text opening at ``i`` and the index after it."""
    mark, end, n = statement[i], i + 1, len(statement)
    while True:
        while end < n and statement[end] != mark:
            end += 2 if statement[end] == "\\" and mark != "`" and not raw else 1
        if end >= n:
            if strict:
                reason = "an unterminated quoted text"
                raise _refused(reason)
            return statement[i + 1 :], n
        if mark == "`" and statement.startswith("``", end):
            end += 2
            continue
        value = statement[i + 1 : end]
        return (value.replace("``", "`") if mark == "`" else value), end + 1


def _comment_end(statement: str, start: int, *, strict: bool) -> int:
    """Return where the line comment at ``start`` ends; strict refuses one read two ways, lenient reads it as Spark."""
    end = line_comment_end(statement, start)
    if end is not None:
        return end
    if strict:
        reason = "a line comment read two ways"
        raise _refused(reason)
    match = _SPARK_COMMENT.match(statement, start)
    return match.end() if match else len(statement)


def _lex(statement: str, *, strict: bool = True) -> list[_Token]:
    """Split ``statement`` into tokens; strict refuses unterminated text, lenient lets it run to the end."""
    tokens: list[_Token] = []
    i, n = 0, len(statement)
    while i < n:
        char = statement[i]
        if char.isspace():
            i += 1
        elif statement.startswith("--", i):
            end = _comment_end(statement, i, strict=strict)
            tokens.append(_Token("comment", statement[i + 2 : end], i, end))
            i = end
        elif statement.startswith("/*", i):
            close = block_comment_close(statement, i)
            if close is None and strict:
                reason = "an unterminated block comment"
                raise _refused(reason)
            stop = n if close is None else close
            tokens.append(_Token("comment", statement[i + 2 : n if close is None else close - 2], i, stop))
            i = stop
        elif char in "`\"'":
            raw = char != "`" and bool(tokens) and tokens[-1].end == i and tokens[-1].value in ("r", "R")
            if raw:
                tokens.pop()
            value, end = _quoted(statement, i, raw=raw, strict=strict)
            tokens.append(_Token("text" if char == "'" else "ident", value, i, end))
            i = end
        elif match := _WORD.match(statement, i):
            tokens.append(_Token("word", match.group(), i, match.end()))
            i = match.end()
        else:
            tokens.append(_Token("punct", char, i, i + 1))
            i += 1
    return tokens


def _is(token: _Token | None, kind: str, value: str | None = None) -> bool:
    return token is not None and token.kind == kind and (value is None or token.value.casefold() == value)


def _at(code: list[_Token], k: int) -> _Token | None:
    return code[k] if 0 <= k < len(code) else None


def _chain(code: list[_Token], k: int) -> int:
    """Return the index after the identifier chain starting at ``code[k]`` (parts joined by dots)."""
    k += 1
    while _is(_at(code, k), "punct", ".") and _at(code, k + 1) is not None and code[k + 1].kind in ("word", "ident"):
        k += 2
    return k


def _hyphenated(code: list[_Token]) -> list[_Token]:
    """Return ``code`` with names joined by a ``-`` touching both sides (``my-cat``) read as one word."""
    joined: list[_Token] = []
    for token in code:
        if (
            token.kind in ("word", "ident")
            and len(joined) > 1
            and _is(joined[-1], "punct", "-")
            and joined[-1].start == token.start - 1
            and joined[-2].kind in ("word", "ident")
            and joined[-2].end == joined[-1].start
        ):
            joined.pop()
            first = joined.pop()
            token = _Token("word", f"{first.value}-{token.value}", first.start, token.end)  # noqa: PLW2901
        joined.append(token)
    return joined


def _names(code: list[_Token]) -> set[tuple[str, ...]]:
    """Return every identifier chain of ``code`` and its leading runs, case-folded; quoted parts also split at dots.

    Chains are read with the comments dropped and with each comment breaking the chain it sits in, and again with
    names joined by an unspaced hyphen read as one part, as the warehouse may read ``my-cat``.
    """
    names: set[tuple[str, ...]] = set()
    plain = [token for token in code if token.kind != "comment"]
    for tokens in (code, plain, _hyphenated(code), _hyphenated(plain)):
        k = 0
        while k < len(tokens):
            if tokens[k].kind not in ("word", "ident"):
                k += 1
                continue
            end = _chain(tokens, k)
            parts = [token.value.casefold() for token in tokens[k:end:2]]
            for chain in (tuple(parts), tuple(piece for part in parts for piece in part.split("."))):
                names.update(chain[:size] for size in range(1, len(chain) + 1))
            k = end
    return names


def _field(code: list[_Token], k: int) -> bool:
    """Tell whether ``code[k]`` is a part of a name or a field: after a ``.``, or glued after a JSON path ``:``."""
    before = _at(code, k - 1)
    if _is(before, "punct", "."):
        return True
    return (
        before is not None
        and _is(before, "punct", ":")
        and before.end == code[k].start
        and not _is(_at(code, k - 2), "punct", ":")
    )


def _dynamic(code: list[_Token], *, statement: bool = True) -> str | None:
    """Return the construct of ``code`` that names a relation dynamically or by path, else ``None``.

    A function is matched by the last part of its name, whatever qualifies it (``system.builtin.read_files(``).
    ``EXECUTE`` is a keyword only among the statement's own tokens, so it is not looked for in the text of a literal,
    a comment or a quoted identifier (``statement`` false).
    """
    for k, token in enumerate(code):
        if token.kind not in ("word", "ident"):
            continue
        word = token.value.casefold()
        if statement and token.kind == "word" and word == "execute" and not _is(_at(code, k - 1), "punct", "."):
            return "EXECUTE"
        last = word.rsplit(".", 1)[-1]
        if (last in _DYNAMIC or last.startswith("read_")) and _is(_at(code, k + 1), "punct", "("):
            return f"{last}("
    k = 0
    while k < len(code):
        if code[k].kind not in ("word", "ident"):
            k += 1
            continue
        end = _chain(code, k)
        parts = code[k:end:2]
        if len(parts) > 1 and any(part.kind == "ident" and ("/" in part.value or ":" in part.value) for part in parts):
            return ".".join(part.value for part in parts)
        k = end
    return None


def _relation(code: list[_Token], k: int) -> str | None:
    """Return why the relation starting at ``code[k]`` does not resolve to a plain name, else ``None``."""
    token = _at(code, k)
    if _is(token, "word", "lateral"):
        k, token = k + 1, _at(code, k + 1)
    if token is None:
        return "a FROM or JOIN with no relation"
    if _is(token, "punct", "("):
        return None
    if token.kind not in ("word", "ident"):
        return f"a relation written as {token.value!r}"
    end = _chain(code, k)
    parts = code[k:end:2]
    name = ".".join(part.value for part in parts)
    if any(part.kind == "ident" and ("/" in part.value or ":" in part.value) for part in parts):
        return f"the path {name}"
    if len(parts) > _PARTS and not _is(_at(code, end), "punct", "("):
        return f"{name}, more than [catalog.][schema.]name"
    return None


def _unresolved(code: list[_Token]) -> str | None:
    """Return the first relation reference after FROM, JOIN or a FROM-list comma that does not resolve, else ``None``.

    Each parenthesis depth keeps the function that opened it, whether a query started inside it and whether it is in
    a ``FROM`` list; an unbalanced parenthesis does not resolve either.
    """
    frames: list[dict[str, Any]] = [{"opener": None, "query": True, "listing": False}]
    for k, token in enumerate(code):
        frame, before = frames[-1], _at(code, k - 1)
        if _is(token, "punct", "("):
            opener = before.value.casefold() if before is not None and before.kind == "word" else None
            frames.append({"opener": opener, "query": False, "listing": False})
            continue
        if _is(token, "punct", ")"):
            if len(frames) == 1:
                return "an unbalanced parenthesis"
            frames.pop()
            continue
        starts = _is(token, "punct", ",") and frame["listing"]
        if token.kind == "word" and not _field(code, k):
            word = token.value.casefold()
            if word in _CLAUSES:
                frame["listing"] = False
                frame["query"] = frame["query"] or word in ("select", "with")
            elif word == "join" or (
                word == "from"
                and not _is(before, "word", "distinct")
                and (frame["query"] or frame["opener"] not in _FROM_FUNCTIONS)
            ):
                frame["listing"] = starts = True
        if starts and (reason := _relation(code, k + 1)):
            return reason
    return "an unbalanced parenthesis" if len(frames) > 1 else None


def _inspect(
    statement: str, *, strict: bool = True, depth: int = 0
) -> tuple[list[_Token], set[tuple[str, ...]], str | None]:
    """Return the tokens of ``statement``, the names it may reach and any dynamic or path construct.

    Beyond the tokens themselves, the content of each string literal, comment and quoted identifier is lexed again
    (leniently) and inspected the same way, and so is the statement with its identifier quotes dropped, so a lexer
    that disagrees with the warehouse about where a literal or a name ends still refuses; only the keyword ``EXECUTE``
    is looked for in the statement alone, since no such text makes it a keyword. Text nested deeper than any query
    needs is refused rather than read.
    """
    if depth > _NESTING:
        reason = "quoted text nested too deeply to read"
        raise _refused(reason)
    tokens = _lex(statement, strict=strict)
    code = [token for token in tokens if token.kind != "comment"]
    names, dynamic = _names(tokens), _dynamic(code, statement=depth == 0)
    inner = [token.value for token in tokens if token.kind in ("text", "comment", "ident") and token.value]
    if "`" in statement or '"' in statement:
        inner.append(statement.replace("`", "").replace('"', ""))
    for text in inner:
        _, more, construct = _inspect(text, strict=False, depth=depth + 1)
        names |= more
        dynamic = dynamic or construct
    return tokens, names, dynamic


def plain_table(name: object) -> str:
    """Return ``name`` when it is a plain table name, else raise :class:`ValidationError`."""
    text = str(name)
    if not TABLE.match(text):
        msg = f"table must be a plain [catalog.][schema.]name, got {text!r}"
        raise ValidationError(msg)
    return text


def _parts(name: str) -> tuple[str, ...]:
    return tuple(name.casefold().split("."))


def _matches(left: tuple[str, ...], right: tuple[str, ...]) -> bool:
    """Tell whether one name is the other with less qualification (or the same name)."""
    size = min(len(left), len(right))
    return left[-size:] == right[-size:]


def _readings(statement: str) -> tuple[str, ...]:
    r"""Return every case-folded reading of ``statement`` a table name may hide in.

    The text is read with and without its comments (a comment marker may sit inside a string literal, which a text
    check cannot tell apart), with line comments ended at the first ``\n`` and again per the Spark lexer, and with
    identifier quotes dropped or turned into spaces, whitespace around dots collapsed. Matching on all of them only
    ever adds refusals.
    """
    return tuple(
        _DOT.sub(".", text.replace("`", mark).replace('"', mark)).casefold()
        for text in (statement, _COMMENT.sub(" ", statement), _SPARK_COMMENTS.sub(" ", statement))
        for mark in ("", " ")
    )


def plain_column(name: object) -> str:
    """Return ``name`` when it is a plain column name, else raise :class:`ValidationError`."""
    text = str(name)
    if not COLUMN.match(text):
        msg = f"column must be a plain name, got {text!r}"
        raise ValidationError(msg)
    return text


class Scope:
    """The server's execution slice, resolved once on first use."""

    def __init__(  # noqa: PLR0913 - keyword-only knobs
        self,
        project: Path | str = ".",
        selection: str | None = None,
        *,
        environment: str = "free",
        target: str | None = None,
        environ: Mapping[str, str] | None = None,
        aliases: Callable[[str], tuple[str, ...]] | None = None,
    ) -> None:
        """Keep what resolves the slice; nothing is read until a tool needs it.

        ``aliases`` maps a table name to the other names the project knows it by (logical and physical); the default
        reads them from the project's task graph, and a project the graph cannot read has none.
        """
        self._project = Path(project)
        self._selection = selection
        self._execution = ExecutionContext(environment=environment, bundle_target=target)
        self._environ = environ
        self._aliases = aliases or self._graph_aliases
        self._outputs: tuple[Any, ...] | None = None
        self._resolved = False
        self._slice: ExecutionSlice | None = None

    def _graph_aliases(self, name: str) -> tuple[str, ...]:
        if self._outputs is None:
            from bricksmith.graph import load_graph  # noqa: PLC0415 - loaded only when a slice is declared

            try:
                self._outputs = tuple(load_graph(self._project).outputs)
            except BricksmithError:
                self._outputs = ()
        folded = name.casefold()
        for output in self._outputs:
            if folded in (output.name.casefold(), output.physical.casefold()):
                return (output.name, output.physical)
        return ()

    def slice(self) -> ExecutionSlice | None:
        """Return the slice (``None`` when the project declares none); refuses a missing selection."""
        if not self._resolved:
            from bricksmith.slicing import with_slice  # noqa: PLC0415 - loaded with the first sliced read

            context = with_slice(self._execution, self._project, self._selection, environ=self._environ)
            self._slice, self._resolved = context.slice, True
        return self._slice

    def label(self) -> str | None:
        """Return the selection as ``dimension=values``, or ``None`` when the project declares no slice."""
        scope = self.slice()
        return None if scope is None else f"{scope.dimension}={scope.label()}"

    def _names(self, key: str) -> tuple[tuple[str, ...], ...]:
        return tuple(_parts(name) for name in (key, *self._aliases(key)))

    def column(self, table: str) -> str | None:
        """Return the column owning the slice in ``table`` (by any name the project knows), else ``None``.

        Names match in any case and any qualification: ``orders`` and ``shop.orders`` reach a table declared as
        ``main.shop.orders``, since the server cannot know the session's current catalog and schema. A name that
        reaches declared tables with different columns is refused rather than read bare.
        """
        scope = self.slice()
        if scope is None:
            return None
        exact = scope.column_of(table, *self._aliases(table))
        if exact is not None:
            return exact
        wanted = _parts(table)
        exact_keys = [key for key in scope.tables if any(wanted == name for name in self._names(key))]
        keys = exact_keys or [key for key in scope.tables if any(_matches(wanted, n) for n in self._names(key))]
        columns = {scope.tables[key] for key in keys}
        if len(columns) > 1:
            msg = (
                f"table {table!r} is ambiguous under [slice]: it may be {', '.join(sorted(keys))}, sliced by different "
                "columns; name it fully qualified"
            )
            raise ValidationError(msg)
        return columns.pop() if columns else None

    def source(self, table: str) -> str:
        """Return the SQL source of ``table``: the quoted table, or its rows inside the slice when one is declared."""
        name = plain_table(table)
        quoted = quote(name)
        scope = self.slice()
        column = None if scope is None or scope.everything else self.column(name)
        if scope is None or column is None:
            return quoted
        values = ", ".join(literal(value) for value in scope.values)
        return f"(SELECT * FROM {quoted} WHERE {quote(column)} IN ({values}))"  # noqa: S608 - quoted and literal

    def refuse(self, statement: str) -> None:
        """Refuse a free-SQL ``statement`` that may read a sliced table while the slice narrows the rows.

        Two checks run and either one refuses. The raw-text check matches the table's spelling over readings of the
        text; it is kept as it was so nothing it refuses is ever accepted. The lexer then tells literals, comments and
        quoted identifiers apart, so a comment marker inside a literal cannot hide a name: it refuses when an
        identifier chain (or one inside a literal, comment or quoted identifier) names a sliced table in any case and
        qualification; when it names a relation dynamically or by path (``IDENTIFIER(``, ``table_changes(``,
        ``cloud_files(``, ``read_*(`` matched by the last part of the function name whatever qualifies it, a quoted
        path, or the keyword ``EXECUTE`` among the statement's own tokens); and when a relation reference does not
        resolve to a plain name. A view or function defined over a sliced table is beyond a text check.
        """
        scope = self.slice()
        if scope is None or scope.everything:
            return
        # Main's raw-text check, kept as it was: the lexer below only ever adds refusals to it.
        readings = _readings(statement)
        chains = {_parts(chain) for text in readings for pattern in _CHAINS for chain in pattern.findall(text)}
        # A trailing part of a chain may be a column (``orders.region``), so each leading run is a candidate table.
        references = {chain[:end] for chain in chains for end in range(1, len(chain) + 1)}
        # The literal spelling of a name or alias, anywhere in the text, still refuses as it always did.
        plain = statement.replace("`", "").casefold()
        named = sorted(
            {
                key
                for key in scope.tables
                for alias in (key, *self._aliases(key))
                if any(_matches(reference, _parts(alias)) for reference in references)
                or re.search(rf"(?<![\w.]){re.escape(alias.casefold())}(?![\w.])", plain)
            }
        )
        if named:
            msg = (
                f"query refused: it names {', '.join(named)}, declared under [slice] for {self.label()}; free SQL "
                "cannot be narrowed to the slice, so read it with table_profile, table_compare or table_export"
            )
            raise ValidationError(msg)
        tokens, lexed, dynamic = _inspect(statement)
        named = sorted(
            {
                key
                for key in scope.tables
                for alias in (key, *self._aliases(key))
                if any(_matches(reference, _parts(alias)) for reference in lexed)
            }
        )
        if named:
            msg = (
                f"query refused: it names {', '.join(named)}, declared under [slice] for {self.label()}; free SQL "
                "cannot be narrowed to the slice, so read it with table_profile, table_compare or table_export"
            )
            raise ValidationError(msg)
        if dynamic:
            reason = f"it names a relation dynamically or by path ({dynamic}) under [slice] for {self.label()}"
            raise _refused(reason)
        unresolved = _unresolved([token for token in tokens if token.kind != "comment"])
        if unresolved:
            reason = (
                f"{unresolved} does not resolve to a plain [catalog.][schema.]name under [slice] for {self.label()}"
            )
            raise _refused(reason)


__all__ = ["COLUMN", "TABLE", "Scope", "plain_column", "plain_table"]
