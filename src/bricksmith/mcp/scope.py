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
from typing import TYPE_CHECKING, Any

from bricksmith.context import ExecutionContext
from bricksmith.errors import BricksmithError, ValidationError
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
#: Whitespace around a dot of a qualified name.
_DOT = re.compile(r"\s*\.\s*")
#: Identifier chains in normalized SQL: plain words, and words with hyphens as a back-quoted name may carry.
_CHAINS = (re.compile(r"(?<![\w.])\w+(?:\.\w+)*"), re.compile(r"(?<![\w.-])[\w-]+(?:\.[\w-]+)*"))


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
    """Return every case-folded reading of ``statement`` a table name may hide in.

    The text is read with and without its comments (a comment marker may sit inside a string literal, which a text
    check cannot tell apart), and with identifier quotes dropped or turned into spaces, whitespace around dots
    collapsed. Matching on all of them only ever adds refusals.
    """
    return tuple(
        _DOT.sub(".", text.replace("`", mark).replace('"', mark)).casefold()
        for text in (statement, _COMMENT.sub(" ", statement))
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
        """Refuse a free-SQL ``statement`` that names a sliced table while the slice narrows the rows."""
        scope = self.slice()
        if scope is None or scope.everything:
            return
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


__all__ = ["COLUMN", "TABLE", "Scope", "plain_column", "plain_table"]
