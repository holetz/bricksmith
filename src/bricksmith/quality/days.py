"""The day the quality measures count in: the local day of this process.

A deadline is a calendar day with no zone. Whatever is compared with one, or written as one, takes its day here.
"""

from __future__ import annotations

from datetime import UTC, date, datetime


def today() -> date:
    """Return the local day of this process."""
    return datetime.now(UTC).astimezone().date()


def day_of(instant: datetime) -> date | None:
    """Return the local day of ``instant``, or ``None`` when no calendar day here holds it.

    An instant with no offset is already a local time, so its own day is returned.
    """
    if instant.utcoffset() is None:
        return instant.date()
    try:
        return instant.astimezone().date()
    except (ValueError, OverflowError):
        return None
