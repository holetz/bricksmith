"""Whether a system table is readable: one ``LIMIT 0`` statement, classified, cached per runner.

The answer has three states. ``available``: the statement succeeded. ``unavailable``: the error names a missing table
or schema (a Beta table not enabled in the workspace, say). ``unknown``: anything else, a permission refusal included,
because a refusal says nothing about whether the table exists; the reason carries the error text.
"""

from __future__ import annotations

import contextlib
import weakref
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

AVAILABLE = "available"
UNAVAILABLE = "unavailable"
UNKNOWN = "unknown"
#: Fragments (lower case) of the error text that name a missing table, view or schema.
_MISSING = ("table_or_view_not_found", "schema_not_found", "cannot be found", "does not exist")
_DENIED = ("permission_denied", "insufficient_permissions", "permission denied", "not authorized", "access denied")


class Runner(Protocol):
    """What the probe needs: the ``run`` of :class:`bricksmith.monitor.stability.sql.SqlRunner`."""

    def run(self, statement: str, params: Mapping[str, object] | None = None) -> Sequence[Any]:
        """Execute ``statement`` and return its rows."""
        ...


@dataclass(frozen=True)
class Availability:
    """The state of one table (``available``, ``unavailable`` or ``unknown``) and why (empty when available)."""

    state: str
    reason: str = ""


_CACHE: weakref.WeakKeyDictionary[object, dict[str, Availability]] = weakref.WeakKeyDictionary()


def _classify(error: Exception) -> Availability:
    text = f"{type(error).__name__}: {error}"
    lowered = text.lower()
    if any(mark in lowered for mark in _DENIED):
        return Availability(UNKNOWN, text)
    if any(mark in lowered for mark in _MISSING):
        return Availability(UNAVAILABLE, text)
    return Availability(UNKNOWN, text)


def probe(runner: Runner | Callable[[str], Any], table: str) -> Availability:
    """Return the :class:`Availability` of ``table`` as ``runner`` sees it; the answer is cached per runner instance.

    ``runner`` is a :class:`Runner` or a callable taking the statement text. ``table`` must be one of the names of
    :mod:`bricksmith.billing.tables` (a validated three-part name); it is part of the statement text.
    """
    cached = _CACHE.get(runner)
    if cached is not None and table in cached:
        return cached[table]
    run: Callable[[str], Any] = getattr(runner, "run", runner)  # type: ignore[assignment]
    try:
        run(f"SELECT 1 FROM {table} LIMIT 0")  # noqa: S608 - a table constant, never a value
        answer = Availability(AVAILABLE)
    except Exception as error:  # noqa: BLE001 - every failure is classified, none escapes
        answer = _classify(error)
    with contextlib.suppress(TypeError):  # a runner that cannot be weakly referenced is probed every time
        _CACHE.setdefault(runner, {})[table] = answer
    return answer


__all__ = ["AVAILABLE", "UNAVAILABLE", "UNKNOWN", "Availability", "Runner", "probe"]
