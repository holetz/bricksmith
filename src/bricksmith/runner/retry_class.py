"""Classify a task error for the retry loop: an out-of-memory failure never repeats on the same profile.

A retry on the same compute meets the same limit again, and on serverless the memory can scale far beyond the gain of
the retry, so the worker fails such a task at once with a diagnosis instead of repeating it.
"""

from __future__ import annotations

OUT_OF_MEMORY = "out_of_memory"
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


def is_out_of_memory(error: BaseException) -> bool:
    """Tell whether ``error`` (or one it chains) is an out-of-memory failure, by class name or message marker."""
    seen: set[int] = set()
    current: BaseException | None = error
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if any(cls.__name__.lower() in _CLASS_NAMES for cls in type(current).__mro__):
            return True
        text = str(current).lower()
        if any(marker in text for marker in _MARKERS):
            return True
        current = current.__cause__ or current.__context__
    return False


def diagnosis(error: BaseException, compute: str, attempt: int) -> dict[str, str]:
    """Return the error record of a task failed for memory: the code, the original error and what to change."""
    return {
        "code": OUT_OF_MEMORY,
        "message": (
            f"out of memory on {compute} at attempt {attempt}; not retried on the same profile "
            f"(raise the compute size or reduce the slice): {error}"
        ),
        "type": type(error).__name__,
    }


__all__ = ["OUT_OF_MEMORY", "diagnosis", "is_out_of_memory"]
