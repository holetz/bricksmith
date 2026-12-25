"""The day the spec store counts in: the local day of this process.

The dates of a spec (``date``, ``approved.date``, ``start``, ``target``) carry no zone: the launcher stamps them in the
local day of the machine that writes. Whatever is compared with one of them, or written as one, takes its day here.
Instants stay in UTC.
"""

from __future__ import annotations

from datetime import UTC, date, datetime

from bricksmith.portal.work.health import day


def today() -> date:
    """Return the local day of this process."""
    return datetime.now(UTC).astimezone().date()


def age_of(created: object) -> int | None:
    """Return the days since the day ``created`` (0 for one still to come), or ``None`` when it is not a date."""
    found = day(str(created or ""))
    return max((today() - date.fromisoformat(found)).days, 0) if found else None


def day_of(instant: str) -> str | None:
    """Return the local day of an ISO ``instant``, or ``None`` when it is not one or no calendar day here holds it."""
    try:
        return datetime.fromisoformat(instant).astimezone().date().isoformat()
    except (ValueError, OverflowError):
        return None


def start_of(local_day: str) -> str:
    """Return the instant the local day ``local_day`` starts at, in UTC; a text without one is returned as it came."""
    try:
        return datetime.fromisoformat(local_day).astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    except (ValueError, OverflowError):
        return local_day
