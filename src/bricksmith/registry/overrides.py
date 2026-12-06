"""Declared column overrides: validity, expiry and the class of every task-versus-registry difference."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import datetime as dt
    from collections.abc import Iterable

    from bricksmith.registry.checks import _Add
    from bricksmith.registry.model import OverrideSpec, Registry

DECLARED = "declared"
PROMOTE = "promote"
HUMAN_DECISION = "human decision"
REMOVE = "remove"


def normal(type_text: str) -> str:
    """Return a type text without whitespace and in lower case."""
    return re.sub(r"\s+", "", type_text).lower()


def same_type(declared: str, registered: str) -> bool:
    """Compare two type texts; when only one carries parameters (``decimal`` vs ``decimal(18,2)``) the bases decide."""
    left, right = normal(declared), normal(registered)
    if ("(" in left) != ("(" in right):
        return re.sub(r"\(.*$", "", left) == re.sub(r"\(.*$", "", right)
    return left == right


def find_override(registry: Registry, table: str, column: str, declared: str) -> OverrideSpec | None:
    """Return the declaration of ``table.column`` that allows ``declared`` as its type, or None."""
    return next(
        (o for o in registry.overrides if o.table == table and o.column == column and same_type(declared, o.type)),
        None,
    )


def classify_mismatch(tables: Iterable[str]) -> str:
    """Class of an undeclared override: ``promote`` when two tables agree on it, else ``human decision``."""
    return PROMOTE if len(set(tables)) > 1 else HUMAN_DECISION


def mismatch_message(column: str, declared: str, registered: str, kind: str, tables: Iterable[str]) -> str:
    """Text of the ``registry.type_mismatch`` finding, carrying its class and the next step."""
    where = ", ".join(sorted(set(tables)))
    if kind == PROMOTE:
        step = f"promote: the registry type should become {declared} (same override in {where})"
    else:
        step = "human decision: declare the override in the registry with a reason, author and expiry, or fix the task"
    return f"column '{column}' is declared {declared} but the registry says {registered}; {step}"


def override_findings(registry: Registry, today: dt.date, add: _Add) -> None:
    """Record the findings of the declarations themselves: expired, pointing at nothing, or no longer needed."""
    for override in registry.overrides:
        subject = f"{override.table}.{override.column}"
        if override.deadline < today:
            message = (
                f"override for '{subject}' expired on {override.expires} (author {override.author}): {override.reason}"
            )
            add("override.expired", subject, message, "overrides")
        if override.table not in registry.tables:
            add(
                "override.table_unknown",
                subject,
                f"override names table '{override.table}', which is not in the registry",
                "overrides",
            )
            continue
        base = registry.resolve(override.table, override.column)
        if base is None:
            add(
                "override.column_unknown",
                subject,
                f"override names column '{override.column}', which is undefined",
                "overrides",
            )
        elif base.type and same_type(override.type, base.type):
            message = f"override for '{subject}' equals the registry type {base.type}; {REMOVE} it"
            add("override.unused", subject, message, "overrides")
