"""Registry column ``checks``: a closed grammar rendered to SQL boolean expressions (pure; no Spark).

Three forms are accepted, each over one column:

- ``in('a', 'b')``: allowed values (quoted strings or numbers);
- ``between(0, 100)``: an inclusive range (numbers or quoted strings such as ISO dates);
- ``matches('^[A-Z]{2}$')``: a regular expression the whole value must satisfy
  (a trailing newline fails it).

A null value passes every form; whether a column may be null is ``not_null``'s concern.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable

    from bricksmith.registry.model import Registry

_CALL = re.compile(r"\s*(in|between|matches)\s*\((.*)\)\s*", re.IGNORECASE | re.DOTALL)
_VALUE = re.compile(r"""\s*(?:'((?:[^']|'')*)'|(-?\d+(?:\.\d+)?))\s*(?:,|$)""")


class ConstraintSyntaxError(ValueError):
    """A registry check entry does not follow the grammar."""


@dataclass(frozen=True)
class ColumnConstraint:
    """One pre-write check: ``expr`` must hold (or be null) for every input row."""

    column: str
    description: str
    expr: str


def quote(name: str) -> str:
    """Backtick-quote one column name."""
    return "`" + name.replace("`", "``") + "`"


def literal(value: str | float) -> str:
    """Render a number or a string as a Spark SQL literal."""
    if isinstance(value, str):
        return "'" + value.replace("\\", "\\\\").replace("'", "\\'") + "'"
    return str(value)


def _values(text: str) -> list[str | int | float]:
    values: list[str | int | float] = []
    position = 0
    while position < len(text):
        found = _VALUE.match(text, position)
        if found is None:
            msg = f"cannot read a value at {text[position:].strip()!r}"
            raise ConstraintSyntaxError(msg)
        if found.group(1) is not None:
            values.append(found.group(1).replace("''", "'"))
        else:
            number = found.group(2)
            values.append(float(number) if "." in number else int(number))
        position = found.end()
    return values


def render_check(column: str, entry: str) -> str:
    """Return the SQL boolean expression for ``entry`` over ``column``; raise on a malformed entry."""
    call = _CALL.fullmatch(entry)
    if call is None:
        msg = f"check {entry!r} must be in(...), between(lo, hi) or matches('regex')"
        raise ConstraintSyntaxError(msg)
    kind, body = call.group(1).lower(), call.group(2)
    values = _values(body) if body.strip() else []
    col = quote(column)
    if kind == "in":
        if not values:
            msg = f"check {entry!r} needs at least one allowed value"
            raise ConstraintSyntaxError(msg)
        return f"{col} IN ({', '.join(literal(v) for v in values)})"
    if kind == "between":
        if len(values) != 2:  # noqa: PLR2004 - lower and upper bound
            msg = f"check {entry!r} needs exactly a lower and an upper bound"
            raise ConstraintSyntaxError(msg)
        return f"{col} BETWEEN {literal(values[0])} AND {literal(values[1])}"
    if len(values) != 1 or not isinstance(values[0], str):
        msg = f"check {entry!r} needs exactly one quoted pattern"
        raise ConstraintSyntaxError(msg)
    try:
        re.compile(values[0])
    except re.error as error:
        msg = f"check {entry!r} has an invalid pattern: {error}"
        raise ConstraintSyntaxError(msg) from error
    # Spark RLIKE is a find; anchor it so the whole value must satisfy the pattern. Java's ``$`` also matches
    # before a final line terminator, so end with ``\z`` (end of input): 'AB\n' must not pass ``[A-Z]{2}``.
    anchored = "^(?:" + values[0] + ")\\z"
    return f"{col} RLIKE {literal(anchored)}"


def table_constraints(registry: Registry, table: str, columns: Iterable[str]) -> tuple[ColumnConstraint, ...]:
    """Return the checks the registry declares for the ``columns`` of ``table`` that a write carries.

    Columns the registry table does not list, or that have no resolved definition, yield nothing.
    """
    spec = registry.tables.get(table)
    if spec is None:
        return ()
    present = set(columns)
    found: list[ColumnConstraint] = []
    for name in sorted(spec.columns):
        resolved = registry.resolve(table, name)
        if resolved is None or name not in present:
            continue
        if resolved.not_null:
            found.append(ColumnConstraint(name, f"registry not_null: {name}", f"{quote(name)} IS NOT NULL"))
        found.extend(
            ColumnConstraint(name, f"registry check on {name}: {entry}", render_check(name, entry))
            for entry in resolved.checks
        )
    return tuple(found)


def validate_checks(column: str, entries: Iterable[str]) -> None:
    """Raise ``ConstraintSyntaxError`` when any entry of ``column`` is malformed."""
    for entry in entries:
        render_check(column, entry)
