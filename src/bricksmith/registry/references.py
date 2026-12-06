"""Resolve the ``registry`` references of a declared table schema; stdlib only, no Spark."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from bricksmith.registry.model import Registry

REFERENCE_KEY = "registry"


def reference_of(entry: Mapping[str, object]) -> str | None:
    """Return the registry column a schema entry references (``True`` stands for its own name), or None."""
    value = entry.get(REFERENCE_KEY)
    if value is True:
        return str(entry["name"])
    return value if isinstance(value, str) and value.strip() else None


def resolve_schema(
    entries: Sequence[Mapping[str, object]], registry: Registry, table: str = ""
) -> tuple[list[dict[str, object]], list[str]]:
    """Fill the type and comment a referencing entry inherits from ``registry``.

    ``table`` is the registry key of the table, so its per-table overrides apply. An explicit ``type`` or
    ``comment`` in the entry wins over the registry. Returns the resolved entries (the reference marker removed)
    and the entries whose reference names no registry column, as ``"<column> -> <reference>"``.
    """
    resolved: list[dict[str, object]] = []
    unknown: list[str] = []
    for entry in entries:
        item = {key: value for key, value in entry.items() if key != REFERENCE_KEY}
        reference = reference_of(entry)
        if reference is not None:
            spec = registry.resolve(table, reference)
            if spec is None or not spec.type:
                unknown.append(f"{entry['name']} -> {reference}")
            else:
                item.setdefault("type", spec.type)
                if spec.description.strip():
                    item.setdefault("comment", spec.description)
        resolved.append(item)
    return resolved, unknown
