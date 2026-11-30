"""Pure SQL rendering for governance controls; no I/O."""

from __future__ import annotations

from bricksmith.governance.errors import GovernanceConfigError
from bricksmith.governance.model import COLUMN_TAG, COMMENT, GRANT, MASK, PROPERTY, ROW_FILTER, TAG, Control
from bricksmith.storage.sql import literal, quote

_KEYWORD = {"table": "TABLE", "view": "VIEW", "schema": "SCHEMA", "catalog": "CATALOG"}
_PROPERTIES = {"table": "ALTER TABLE {n} SET TBLPROPERTIES ({k} = {v})",
               "view": "ALTER VIEW {n} SET TBLPROPERTIES ({k} = {v})"}  # fmt: skip


def ident(name: str) -> str:
    """Backtick-quote one identifier (principals may contain dots or spaces)."""
    return "`" + name.replace("`", "``") + "`"


def split_function(value: str) -> tuple[str, tuple[str, ...]]:
    """Split ``fn`` or ``fn(col, col)`` into the function name and its column names, backticks removed."""
    head, paren, tail = value.partition("(")
    function = head.replace("`", "").strip()
    columns = tuple(c.replace("`", "").strip() for c in tail.rstrip().removesuffix(")").split(",")) if paren else ()
    return function, tuple(c for c in columns if c)


def normalise_function(value: str) -> str:
    """Return ``fn(col,col)`` without backticks or spaces, the form declared and live values compare in."""
    function, columns = split_function(value)
    return f"{function}({','.join(columns)})" if columns else function


def _function_sql(value: str) -> tuple[str, str]:
    function, columns = split_function(value)
    return ".".join(ident(p) for p in function.split(".")), ", ".join(ident(c) for c in columns)


def _render_function(control: Control, name: str) -> str:
    function, columns = _function_sql(control.value)
    if control.kind == ROW_FILTER:
        return f"ALTER TABLE {name} SET ROW FILTER {function} ON ({columns})"
    using = f" USING COLUMNS ({columns})" if columns else ""
    return f"ALTER TABLE {name} ALTER COLUMN {quote(control.key)} SET MASK {function}{using}"


def render(control: Control, kind: str) -> str:
    """Return the statement that sets ``control`` on a resource of ``kind``; masks and filters only on a table."""
    name, keyword = quote(control.resource), _KEYWORD[kind]
    if control.kind == TAG:
        return f"ALTER {keyword} {name} SET TAGS ({literal(control.key)} = {literal(control.value)})"
    if control.kind == COLUMN_TAG and kind in ("table", "view"):
        column, _, key = control.key.partition(":")
        return (
            f"ALTER {keyword} {name} ALTER COLUMN {quote(column)} SET TAGS ({literal(key)} = {literal(control.value)})"
        )
    if control.kind == GRANT:
        principal, _, privilege = control.key.rpartition(":")
        return f"GRANT {privilege} ON {keyword} {name} TO {ident(principal)}"
    if control.kind == COMMENT:
        return f"COMMENT ON {'TABLE' if kind == 'view' else keyword} {name} IS {literal(control.value)}"
    if control.kind == PROPERTY and kind in _PROPERTIES:
        return _PROPERTIES[kind].format(n=name, k=literal(control.key), v=literal(control.value))
    if control.kind in (MASK, ROW_FILTER) and kind == "table":
        return _render_function(control, name)
    msg = f"no statement exists for {control.kind} controls on a {kind}"
    raise GovernanceConfigError(msg)
