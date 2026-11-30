"""The retry rule of a monitor table write, shared by the stability and the model monitoring hooks.

Two job tasks can write the same shared table from different processes. A concurrency conflict is retried after a
growing pause; a write that loses the table-creation race (the other task created the table first) is retried at once,
because the rebuilt write now lands as a merge into the table that exists.
"""

from __future__ import annotations

_CREATION_CODES = ("TABLE_OR_VIEW_ALREADY_EXISTS", "DELTA_TABLE_ALREADY_EXISTS")


def is_creation_race(error: BaseException) -> bool:
    """Tell whether ``error`` says the table a write tried to create already exists."""
    text = str(error).upper()
    if any(code in text for code in _CREATION_CODES):
        return True
    return "ALREADY EXISTS" in text and "TABLE" in text


def is_concurrent(error: BaseException) -> bool:
    """Tell whether ``error`` is a concurrency conflict (by class name or text)."""
    return "concurrent" in type(error).__name__.lower() or "CONCURRENT" in str(error).upper()


def pause_before_retry(error: BaseException, attempt: int) -> float | None:
    """Return the seconds to wait before retrying after ``error``, or ``None`` when the error is not retryable."""
    if is_concurrent(error):
        return float(attempt)
    if is_creation_race(error):
        return 0.0
    return None


__all__ = ["is_concurrent", "is_creation_race", "pause_before_retry"]
