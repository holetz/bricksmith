"""A surgical editor of ``bricksmith.toml`` for the portal's settings screen.

The file belongs to the project, so an edit changes only the keys it manages: comments, other tables and key order
survive. A key is *managed* when a line of its table starts ``key =``; a multi-line array is consumed whole. The edit
is text in, text out; :func:`validate` then re-reads the result the way the portal and the AI client will, so a change
that would not load is refused before anything is written, and :func:`write_atomic` replaces the file in one step.
"""

from __future__ import annotations

import difflib
import json
import re
import tomllib
from typing import TYPE_CHECKING, Any

from bricksmith.errors import ConfigError

if TYPE_CHECKING:
    from pathlib import Path

_HEADER = re.compile(r"^\s*\[{1,2}\s*([^\]]+?)\s*\]{1,2}\s*(#.*)?$")
_KEY = re.compile(r"^\s*([A-Za-z0-9_-]+)\s*=")


def render(value: object) -> str:
    """Return ``value`` as a TOML literal: a string, bool, int or a list of strings."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(render(v) for v in value) + "]"
    msg = f"cannot write a {type(value).__name__} to bricksmith.toml"
    raise ConfigError(msg)


def _balance(line: str) -> int:
    """Return the bracket depth a line opens (``[`` minus ``]`` outside strings and comments)."""
    depth, quote, escaped = 0, "", False
    for char in line:
        if quote:
            if escaped:
                escaped = False
            elif char == "\\" and quote == '"':  # basic strings honour escapes; literal strings never do
                escaped = True
            elif char == quote:
                quote = ""
        elif char in "\"'":
            quote = char
        elif char == "#":
            break
        elif char == "[":
            depth += 1
        elif char == "]":
            depth -= 1
    return depth


def _span(lines: list[str], table: str) -> tuple[int, int] | None:
    """Return ``(header index, end index)`` of ``[table]``; the end is where the next header starts."""
    start = None
    for index, line in enumerate(lines):
        found = _HEADER.match(line)
        if found is None:
            continue
        if start is not None:
            return start, index
        if found.group(1) == table and not line.lstrip().startswith("[["):
            start = index
    return None if start is None else (start, len(lines))


def _key_range(lines: list[str], start: int, end: int, key: str) -> tuple[int, int] | None:
    """Return the line range ``[first, last + 1)`` of ``key`` inside a table body, or ``None``."""
    index = start + 1
    while index < end:
        found = _KEY.match(lines[index])
        stop = index + 1
        if found is not None:
            depth = _balance(lines[index].split("=", 1)[1])
            while depth > 0 and stop < end:
                depth += _balance(lines[stop])
                stop += 1
            if found.group(1) == key:
                return index, stop
        index = stop
    return None


def set_key(text: str, table: str, key: str, value: object | None) -> str:
    """Return ``text`` with ``key`` of ``[table]`` set to ``value`` (``None`` removes it); create a missing table."""
    lines = text.splitlines()
    span = _span(lines, table)
    if span is None:
        if value is None:
            return text
        block = [f"[{table}]", f"{key} = {render(value)}"]
        gap = [""] if lines and lines[-1].strip() else []
        return "\n".join([*lines, *gap, *block]) + "\n"
    start, end = span
    found = _key_range(lines, start, end, key)
    if found is not None:
        first, last = found
        lines[first:last] = [] if value is None else [f"{key} = {render(value)}"]
    elif value is not None:
        lines.insert(start + 1, f"{key} = {render(value)}")
    return "\n".join(lines) + "\n"


def apply(text: str, changes: list[tuple[str, str, object | None]]) -> str:
    """Apply ``(table, key, value)`` changes in order."""
    for table, key, value in changes:
        text = set_key(text, table, key, value)
    return text


def validate(text: str) -> dict[str, Any]:
    """Parse ``text`` as the portal and the AI client do; raise :class:`ConfigError` naming what is wrong."""
    from bricksmith.ai.config import parse_ai_config  # noqa: PLC0415 - loaded where used
    from bricksmith.portal.config import from_data  # noqa: PLC0415

    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        msg = f"bricksmith.toml would not be valid TOML: {error}"
        raise ConfigError(msg) from None
    from_data(data)
    parse_ai_config(data)
    return data


def diff(before: str, after: str, name: str = "bricksmith.toml") -> str:
    """Return the unified diff from ``before`` to ``after`` (empty when they are equal)."""
    return "".join(
        difflib.unified_diff(
            before.splitlines(keepends=True), after.splitlines(keepends=True), f"a/{name}", f"b/{name}", n=2
        )
    )


def write_atomic(path: Path, text: str) -> None:
    """Replace ``path`` with ``text`` through a temporary sibling, so a reader never sees half a file."""
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(text, encoding="utf-8", newline="\n")
    temporary.replace(path)


__all__ = ["apply", "diff", "render", "set_key", "validate", "write_atomic"]
