"""Classify a task error for the retry loop: memory and deterministic failures never repeat.

A retry on the same compute meets the same limit again, and on serverless the memory can scale far beyond the gain of
the retry, so the worker fails such a task at once with a diagnosis instead of repeating it.

A deterministic failure (a permission the identity lacks, a column that does not resolve, a null in a not-null column,
a value too long for its column) fails the same way on every attempt. :func:`deterministic_condition` matches the
engine's error condition (``getCondition()``/``getErrorClass()``, else a leading ``[CONDITION]`` in the message)
against an explicit list, :data:`DETERMINISTIC_CONDITIONS` by default, which a project extends.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator

OUT_OF_MEMORY = "out_of_memory"
#: The error code of a task failed at once for a listed deterministic condition.
DETERMINISTIC_ERROR = "deterministic_error"
#: The engine error conditions that fail the same way on every attempt; an entry also matches its sub-conditions.
DETERMINISTIC_CONDITIONS: tuple[str, ...] = (
    "PERMISSION_DENIED",
    "INSUFFICIENT_PERMISSIONS",
    "UNRESOLVED_COLUMN",
    "DELTA_NOT_NULL_CONSTRAINT_VIOLATED",
    "NOT_NULL_CONSTRAINT_VIOLATION",
    "DELTA_EXCEED_CHAR_VARCHAR_LIMIT",
    "EXCEED_LIMIT_LENGTH",
)
_CONDITION = re.compile(r"\[([A-Z][A-Z0-9_]*(?:\.[A-Z0-9_]+)*)\]")
_CLASS_NAMES = frozenset({"memoryerror", "outofmemoryerror", "sparkoutofmemoryerror"})
_MARKERS = (
    "outofmemoryerror",
    "java.lang.outofmemory",
    "sparkoutofmemory",
    "out of memory",
    "oom-kill",
    "oomkilled",
    "exit code 137",
    "exit status 137",
    "memory limit exceeded",
    "memoryoverhead",
)


def _chain(error: BaseException) -> Iterator[BaseException]:
    """Yield ``error`` and every error it chains, once each."""
    seen: set[int] = set()
    current: BaseException | None = error
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        yield current
        current = current.__cause__ or current.__context__


def is_out_of_memory(error: BaseException) -> bool:
    """Tell whether ``error`` (or one it chains) is an out-of-memory failure, by class name or message marker."""
    for current in _chain(error):
        if any(cls.__name__.lower() in _CLASS_NAMES for cls in type(current).__mro__):
            return True
        text = str(current).lower()
        if any(marker in text for marker in _MARKERS):
            return True
    return False


def _own_condition(error: BaseException) -> str | None:
    for accessor in ("getCondition", "getErrorClass"):
        method = getattr(error, accessor, None)
        if callable(method):
            try:
                value = method()
            except Exception:  # noqa: BLE001, S112 - an accessor that fails tells nothing
                continue
            if isinstance(value, str) and value:
                return value
    found = _CONDITION.search(str(error))
    return found.group(1) if found else None


def error_condition(error: BaseException) -> str | None:
    """Return the engine error condition of ``error`` or of the first error it chains that has one, else ``None``."""
    return next((c for c in map(_own_condition, _chain(error)) if c), None)


def deterministic_condition(error: BaseException, conditions: Iterable[str] = DETERMINISTIC_CONDITIONS) -> str | None:
    """Return the listed condition ``error`` matches (the condition itself or a sub-condition of it), else ``None``."""
    condition = error_condition(error)
    if condition is None:
        return None
    upper = condition.upper()
    return next((c for c in conditions if upper == c.upper() or upper.startswith(c.upper() + ".")), None)


def deterministic_diagnosis(error: BaseException, condition: str, attempt: int) -> dict[str, str]:
    """Return the error record of a task failed at once for the deterministic ``condition``."""
    return {
        "code": DETERMINISTIC_ERROR,
        "condition": condition,
        "message": f"deterministic failure {condition} at attempt {attempt}; not retried: {error}",
        "type": type(error).__name__,
    }


def diagnosis(error: BaseException, compute: str, attempt: int) -> dict[str, str]:
    """Return the error record of a task failed for memory: the code, the original error and what to change."""
    return {
        "code": OUT_OF_MEMORY,
        "message": (
            f"out of memory on {compute} at attempt {attempt}; not retried on the same profile "
            "(raise the compute size, reduce the slice, or route the task to a multi-node worker class with "
            f'ops = {{"worker_class": NAME}}): {error}'
        ),
        "type": type(error).__name__,
    }


__all__ = [
    "DETERMINISTIC_CONDITIONS",
    "DETERMINISTIC_ERROR",
    "OUT_OF_MEMORY",
    "deterministic_condition",
    "deterministic_diagnosis",
    "diagnosis",
    "error_condition",
    "is_out_of_memory",
]
