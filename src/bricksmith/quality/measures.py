"""Information-quality measures: first-published against revised values per table, and delivery deadlines with delay.

**Revisions.** A JSON revision ledger holds one row per value a table published for a period:
``{"table", "period", "value", "version", "at"}``, ``version`` being the table version recorded at publication.
:func:`revisions` takes, per table and period, the first row (by ``at``, then ``version``) as the first-published value
and the last as the revised one, and answers the deviation between them. :func:`record_revision` builds a row and
appends it only with ``apply=True``.

**Deliveries.** A project declares, per delivery, the period, the milestone that marks it done and a deadline, with an
optional cause for a delay. :func:`deliveries` reads the milestone ledger's entries (only standing declarations count,
see :func:`bricksmith.runner.milestones.standing`) and answers whether each delivery is on time, late, pending or
overdue, how many days late, and whether a delay has no declared cause.

:func:`parse` validates the ``revisions``, ``milestones`` and ``deliveries`` keys of ``[portal.quality]``.
"""

# ruff: noqa: EM101, EM102, TRY003 - configuration errors carry their own specific messages

from __future__ import annotations

import datetime as dt
import json
import math
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from bricksmith.errors import ConfigError
from bricksmith.quality.days import day_of
from bricksmith.quality.days import today as local_today

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping
    from pathlib import Path

    from bricksmith.runner.milestones import MilestoneEntry

ON_TIME = "on_time"
LATE = "late"
PENDING = "pending"
OVERDUE = "overdue"
DELIVERY_STATES = (OVERDUE, LATE, PENDING, ON_TIME)
_DELIVERY_KEYS = frozenset({"period", "milestone", "deadline", "cause"})
_TABLE = "[portal.quality]"


def _fail(message: str) -> ConfigError:
    return ConfigError(f"{_TABLE}: {message}")


def _day(value: object) -> dt.date | None:
    """Return ``value`` as a date (a date, a datetime or an ISO string), or ``None`` when it is not one.

    An instant with an offset is the local day it falls on.
    """
    if isinstance(value, dt.datetime):
        return day_of(value)
    if isinstance(value, dt.date):
        return value
    if not isinstance(value, str):
        return None
    try:
        return day_of(dt.datetime.fromisoformat(value))
    except ValueError:
        return None


@dataclass(frozen=True)
class Delivery:
    """One declared delivery: the period, the milestone that marks it done, its deadline and a declared cause."""

    period: str
    milestone: str
    deadline: dt.date
    cause: str = ""


@dataclass(frozen=True)
class MeasuresDeclaration:
    """The revision ledger file, the milestone entries file and the declared deliveries."""

    revisions: str = ""
    milestones: str = ""
    deliveries: tuple[Delivery, ...] = ()


def _path(table: Mapping[str, Any], key: str) -> str:
    value = table.get(key, "")
    if not isinstance(value, str):
        raise _fail(f"{key} must be a file path")
    return value.strip()


def _text(row: Mapping[str, Any], key: str, where: str) -> str:
    value = row.get(key, "")
    if not isinstance(value, str) or not value.strip():
        raise _fail(f"{where} {key} must be a non-empty string")
    return value.strip()


def _delivery(row: object, index: int) -> Delivery:
    where = f"delivery #{index}"
    if not isinstance(row, dict):
        raise _fail(f"{where} must be a table")
    unknown = sorted(set(row) - _DELIVERY_KEYS)
    if unknown:
        raise _fail(f"{where} has unknown keys: {', '.join(unknown)} (known: {', '.join(sorted(_DELIVERY_KEYS))})")
    deadline = _day(row.get("deadline"))
    if deadline is None:
        raise _fail(f"{where} deadline must be a YYYY-MM-DD date")
    cause = row.get("cause", "")
    if not isinstance(cause, str):
        raise _fail(f"{where} cause must be a string")
    return Delivery(_text(row, "period", where), _text(row, "milestone", where), deadline, cause.strip())


def parse(table: Mapping[str, Any]) -> MeasuresDeclaration:
    """Validate the measure keys of ``[portal.quality]``; raise :class:`ConfigError` otherwise."""
    rows = table.get("deliveries", [])
    if not isinstance(rows, list):
        raise _fail("deliveries must be an array of tables")
    declared = tuple(_delivery(row, n) for n, row in enumerate(rows, 1))
    keys = [(d.period, d.milestone) for d in declared]
    repeated = [f"#{n}" for n, key in enumerate(keys, 1) if keys.count(key) > 1]
    if repeated:
        raise _fail(f"deliveries must not repeat a period and milestone: delivery {', '.join(repeated)}")
    return MeasuresDeclaration(_path(table, "revisions"), _path(table, "milestones"), declared)


# --- revisions ------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Revision:
    """One value a table published for a period, with the table version recorded at publication."""

    table: str
    period: str
    value: float
    at: dt.date
    version: int | None = None

    def to_dict(self) -> dict[str, Any]:
        """Return the ledger row."""
        return {
            "table": self.table, "period": self.period, "value": self.value, "version": self.version,
            "at": self.at.isoformat(),
        }  # fmt: skip


def _revision(row: object) -> Revision | None:
    """Return the row as a :class:`Revision`, or ``None`` when it is unreadable."""
    if not isinstance(row, dict):
        return None
    table, period, value, version = row.get("table"), row.get("period"), row.get("value"), row.get("version")
    at = _day(row.get("at"))
    if not (isinstance(table, str) and table.strip() and isinstance(period, str) and period.strip()) or at is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        return None
    if version is not None and (isinstance(version, bool) or not isinstance(version, int)):
        return None
    return Revision(table.strip(), period.strip(), float(value), at, version)


@dataclass(frozen=True)
class PeriodRevision:
    """One table and period: the first-published value, the latest revised value and the deviation between them."""

    period: str
    first: Revision
    revised: Revision
    revisions: int

    @property
    def deviation(self) -> float:
        """Return ``revised - first``."""
        return self.revised.value - self.first.value

    @property
    def relative(self) -> float | None:
        """Return the deviation over the absolute first value, or ``None`` when the first value is zero."""
        return None if self.first.value == 0 else self.deviation / abs(self.first.value)

    @property
    def changed(self) -> bool:
        """Return whether the revised value differs from the first published one."""
        return self.deviation != 0

    def payload(self) -> dict[str, Any]:
        """Return JSON-able fields."""
        return {
            "period": self.period, "first": self.first.value, "first_at": self.first.at.isoformat(),
            "first_version": self.first.version, "revised": self.revised.value,
            "revised_at": self.revised.at.isoformat(), "revised_version": self.revised.version,
            "revisions": self.revisions, "deviation": self.deviation, "relative": self.relative,
            "changed": self.changed,
        }  # fmt: skip


@dataclass(frozen=True)
class TableRevisions:
    """Every period of one table, with how many were revised and the largest relative deviation."""

    table: str
    periods: tuple[PeriodRevision, ...]

    @property
    def revised(self) -> int:
        """Return how many periods carry a revised value different from the first published one."""
        return sum(p.changed for p in self.periods)

    @property
    def max_relative(self) -> float | None:
        """Return the largest absolute relative deviation, or ``None`` when no period has one."""
        found = [abs(p.relative) for p in self.periods if p.relative is not None]
        return max(found) if found else None

    def payload(self) -> dict[str, Any]:
        """Return JSON-able fields."""
        return {
            "table": self.table, "periods": [p.payload() for p in self.periods], "revised": self.revised,
            "max_relative": self.max_relative,
        }  # fmt: skip


@dataclass(frozen=True)
class RevisionReport:
    """Every table of the revision ledger, and how many rows could not be read."""

    tables: tuple[TableRevisions, ...] = ()
    unreadable: int = 0

    def payload(self) -> dict[str, Any]:
        """Return JSON-able fields."""
        return {"tables": [t.payload() for t in self.tables], "unreadable": self.unreadable}


def revisions(rows: Iterable[object]) -> RevisionReport:
    """Return the first-published against revised value per table and period; unreadable rows are only counted."""
    grouped: dict[tuple[str, str], list[Revision]] = {}
    unreadable = 0
    for row in rows:
        found = _revision(row)
        if found is None:
            unreadable += 1
            continue
        grouped.setdefault((found.table, found.period), []).append(found)
    tables: dict[str, list[PeriodRevision]] = {}
    for (table, period), items in sorted(grouped.items()):
        ordered = _publication_order(items)
        tables.setdefault(table, []).append(PeriodRevision(period, ordered[0], ordered[-1], len(ordered) - 1))
    return RevisionReport(tuple(TableRevisions(t, tuple(p)) for t, p in tables.items()), unreadable)


def _publication_order(items: list[Revision]) -> list[Revision]:
    """Return ``items`` oldest first: by day, then by version only when every row of that day has one.

    The sort is stable, so rows of a day with a missing version keep the ledger's append order instead of a guess.
    """
    versioned = {day for day in {r.at for r in items} if all(r.version is not None for r in items if r.at == day)}
    return sorted(items, key=lambda r: (r.at, (r.version or 0) if r.at in versioned else 0))


def _json_rows(path: Path) -> list[object] | None:
    """Return the JSON list in ``path``, ``None`` when the file is absent or is not a JSON list."""
    try:
        rows = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return rows if isinstance(rows, list) else None


def read_revisions(path: Path) -> RevisionReport:
    """Return :func:`revisions` over the ledger file; an absent or unreadable file has no tables."""
    return revisions(_json_rows(path) or [])


def record_revision(  # noqa: PLR0913 - the ledger, the row's fields and the preview switch
    path: Path,
    table: str,
    period: str,
    value: float,
    *,
    version: int | None = None,
    at: dt.date | None = None,
    apply: bool = False,
) -> dict[str, Any]:
    """Return the ledger row for one published value; append it to the JSON list in ``path`` only with ``apply``.

    A ledger that exists but is not a JSON list is refused rather than overwritten.
    """
    row = Revision(table.strip(), period.strip(), float(value), at or local_today(), version)
    if _revision(row.to_dict()) is None:
        raise ConfigError(f"a revision needs a table, a period and a finite value, got {row.to_dict()!r}")
    if apply:
        existing: list[object] = []
        if path.exists():
            found = _json_rows(path)
            if found is None:
                raise ConfigError(f"{path} is not a JSON list of revisions; nothing was written")
            existing = found
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps([*existing, row.to_dict()], indent=2) + "\n", encoding="utf-8")
    return row.to_dict()


# --- deliveries -----------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class DeliveryState:
    """One delivery evaluated: its state, the declaration date, the delay in days and whether a delay has no cause."""

    delivery: Delivery
    state: str
    delivered: dt.date | None = None
    author: str = ""
    delay_days: int = 0
    closed: str = ""

    @property
    def uncaused(self) -> bool:
        """Return whether the delivery is late or overdue with no declared cause."""
        return self.state in {LATE, OVERDUE} and not self.delivery.cause

    def payload(self) -> dict[str, Any]:
        """Return JSON-able fields."""
        d = self.delivery
        return {
            "period": d.period, "milestone": d.milestone, "deadline": d.deadline.isoformat(), "cause": d.cause,
            "state": self.state, "delivered": self.delivered.isoformat() if self.delivered else None,
            "author": self.author, "delay_days": self.delay_days, "uncaused": self.uncaused,
            **({"closed": self.closed} if self.closed else {}),
        }  # fmt: skip


def _when(stamp: float) -> dt.date | None:
    """Return the local day of an epoch ``stamp``, or ``None`` when it is not a representable time."""
    try:
        return dt.datetime.fromtimestamp(stamp, dt.UTC).astimezone().date()
    except (OverflowError, OSError, ValueError):
        return None


def deliveries(
    declared: Iterable[Delivery],
    entries: Iterable[MilestoneEntry],
    today: dt.date | None = None,
    *,
    append_ordered: bool = False,
) -> list[DeliveryState]:
    """Return each declared delivery's state against the milestone ledger's ``entries``, in declaration order.

    The milestones are folded by the one fold the run gate and ``milestone status`` use. ``entries`` are in append order
    only when the caller says so; a file of entries has no such order, so a milestone with a cancelled declaration is
    then closed and its ``closed`` reason says why.
    """
    from bricksmith.runner.milestones import resolve  # noqa: PLC0415 - the runner package is heavy; load where used

    day = today or local_today()
    by_period: dict[str, list[MilestoneEntry]] = {}
    for entry in entries:
        by_period.setdefault(entry.period, []).append(entry)  # a declaration with no time is folded, never dated
    found: list[DeliveryState] = []
    for item in declared:
        resolution = resolve(by_period.get(item.period, []), append_ordered=append_ordered)
        held = resolution.found.get(item.milestone)
        when = _when(held.at) if held is not None else None
        if held is None or when is None:
            late = (day - item.deadline).days
            reason = resolution.closed.get(item.milestone, "")
            found.append(DeliveryState(item, OVERDUE if late > 0 else PENDING, delay_days=max(late, 0), closed=reason))
            continue
        late = (when - item.deadline).days
        found.append(DeliveryState(item, LATE if late > 0 else ON_TIME, when, held.author, max(late, 0)))
    return found


def unreadable(path: Path) -> str:
    """Return why ``path`` cannot be read as a JSON list, or an empty string when it can or does not exist."""
    try:
        rows = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return ""
    except OSError as error:
        return f"could not be read ({type(error).__name__})"
    except ValueError:
        return "is not valid JSON"
    return "" if isinstance(rows, list) else "is not a JSON list"


def milestone_entries(path: Path) -> tuple[list[MilestoneEntry], int]:
    """Return the milestone entries in ``path`` and how many of its rows are not one.

    The file is a JSON list of entries or a ``milestone status --json`` payload; an absent one has no entries, and one
    that holds neither is a :class:`ConfigError` naming ``path``: read as empty, every past deadline would be overdue.
    An undo is kept whatever its time, because dropping one would let the declaration it cancelled count as delivered.
    """
    from bricksmith.runner.milestones import UNDO, MilestoneEntry, MilestoneError  # noqa: PLC0415 - the runner is heavy

    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return [], 0
    except (OSError, ValueError) as error:
        why = "is not valid JSON" if isinstance(error, ValueError) else f"could not be read ({type(error).__name__})"
        raise ConfigError(f"milestones file {path} {why}") from error
    rows = data.get("entries") if isinstance(data, dict) else data
    if not isinstance(rows, list):
        raise ConfigError(f"milestones file {path} holds no list of entries")
    found: list[MilestoneEntry] = []
    for row in rows:
        try:
            entry = MilestoneEntry.from_dict(row)
        except (KeyError, TypeError, ValueError, AttributeError, MilestoneError):
            continue
        if entry.action == UNDO or _when(entry.at) is not None:  # an undo cancels its target whatever its time
            found.append(entry)
    return found, len(rows) - len(found)


def read_milestones(path: Path) -> list[MilestoneEntry]:
    """Return the readable entries of :func:`milestone_entries`, which also says how many are not."""
    return milestone_entries(path)[0]


__all__ = [
    "DELIVERY_STATES", "LATE", "ON_TIME", "OVERDUE", "PENDING", "Delivery", "DeliveryState", "MeasuresDeclaration",
    "PeriodRevision", "Revision", "RevisionReport", "TableRevisions", "deliveries", "milestone_entries",
    "parse", "read_milestones", "read_revisions", "record_revision", "revisions", "unreadable",
]  # fmt: skip
