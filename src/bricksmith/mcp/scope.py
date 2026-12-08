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


def plain_table(name: object) -> str:
    """Return ``name`` when it is a plain table name, else raise :class:`ValidationError`."""
    text = str(name)
    if not TABLE.match(text):
        msg = f"table must be a plain [catalog.][schema.]name, got {text!r}"
        raise ValidationError(msg)
    return text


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

    def column(self, table: str) -> str | None:
        """Return the column owning the slice in ``table`` (by any name the project knows), else ``None``."""
        scope = self.slice()
        if scope is None:
            return None
        return scope.column_of(table, *self._aliases(table))

    def source(self, table: str) -> str:
        """Return the SQL source of ``table``: the quoted table, or its rows inside the slice when one is declared."""
        name = plain_table(table)
        quoted = quote(name)
        scope = self.slice()
        column = self.column(name)
        if scope is None or column is None or scope.everything:
            return quoted
        values = ", ".join(literal(value) for value in scope.values)
        return f"(SELECT * FROM {quoted} WHERE {quote(column)} IN ({values}))"  # noqa: S608 - quoted and literal

    def refuse(self, statement: str) -> None:
        """Refuse a free-SQL ``statement`` that names a sliced table while the slice narrows the rows."""
        scope = self.slice()
        if scope is None or scope.everything:
            return
        text = statement.replace("`", "").casefold()
        named = sorted(
            {
                key
                for key in scope.tables
                for alias in (key, *self._aliases(key))
                if re.search(rf"(?<![\w.]){re.escape(alias.casefold())}(?![\w.])", text)
            }
        )
        if named:
            msg = (
                f"query refused: it names {', '.join(named)}, declared under [slice] for {self.label()}; free SQL "
                "cannot be narrowed to the slice, so read it with table_profile, table_compare or table_export"
            )
            raise ValidationError(msg)


__all__ = ["COLUMN", "TABLE", "Scope", "plain_column", "plain_table"]
