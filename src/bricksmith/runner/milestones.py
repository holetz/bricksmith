"""An append-only milestone ledger per period, and the gate that refuses to open a stage without its milestones.

A periodic run moves through stages a person opens. Each opening is a **milestone** declared in the ledger: who
declared it, when, for which period and with which evidence. Nothing in the ledger is ever changed or removed: a
mistaken declaration is cancelled by appending an ``undo`` entry that names the declaration it cancels.

:func:`declare` and :func:`undo` build an entry and append it only with ``apply=True`` (a preview otherwise).
:func:`standing` folds a period's entries into the milestones that currently stand. :class:`MilestoneGate` names the
milestones a queue (:func:`bricksmith.runner.queue.freeze_plan`) or a run (:func:`bricksmith.runner.execute.run_plan`)
requires; opening without one raises :class:`MilestonesMissingError` with every missing name.

The library treats milestone names as opaque strings: naming the stages is the project's business.
:class:`MemoryMilestoneLedger` keeps the entries in process; :mod:`bricksmith.runner.milestones_delta` keeps them in an
append-only Delta table.
"""

from __future__ import annotations

import math
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Protocol

from bricksmith.errors import ValidationError

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

DECLARE = "declare"
UNDO = "undo"
ACTIONS = (DECLARE, UNDO)


class MilestoneError(ValidationError):
    """A declaration or undo was refused; nothing was appended."""

    code = "milestone_refused"


class MilestonesMissingError(ValidationError):
    """A stage requires milestones that do not stand for its period; :attr:`missing` names them."""

    code = "milestones_missing"

    def __init__(self, period: str, missing: Sequence[str]) -> None:
        """Name the period and every missing milestone."""
        self.period, self.missing = period, tuple(missing)
        super().__init__(f"period {period} is missing required milestones: {', '.join(self.missing)}")


@dataclass(frozen=True)
class MilestoneEntry:
    """One ledger row: a declaration, or an undo naming the declaration it cancels in ``undoes``."""

    period: str
    milestone: str
    action: str
    author: str
    at: float
    evidence: str
    entry_id: str
    undoes: str = ""

    def __post_init__(self) -> None:
        """Refuse an unknown action, a blank required field, or an undo that names no declaration."""
        if self.action not in ACTIONS:
            msg = f"a milestone entry action is {' or '.join(ACTIONS)}, got {self.action!r}"
            raise MilestoneError(msg)
        for name in ("period", "milestone", "author", "evidence", "entry_id"):
            if not str(getattr(self, name)).strip():
                msg = f"a milestone entry needs a non-blank {name}"
                raise MilestoneError(msg)
        if (self.action == UNDO) != bool(self.undoes.strip()):
            msg = "an undo names the declaration it cancels, and only an undo does"
            raise MilestoneError(msg)

    def to_dict(self) -> dict[str, object]:
        """Return the JSON form."""
        return {
            "period": self.period,
            "milestone": self.milestone,
            "action": self.action,
            "author": self.author,
            "at": self.at,
            "evidence": self.evidence,
            "entry_id": self.entry_id,
            "undoes": self.undoes,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> MilestoneEntry:
        """Build an entry from its stored form."""
        return cls(
            period=str(data["period"]),
            milestone=str(data["milestone"]),
            action=str(data["action"]),
            author=str(data["author"]),
            at=float(data["at"]),  # type: ignore[arg-type]
            evidence=str(data["evidence"]),
            entry_id=str(data["entry_id"]),
            undoes=str(data.get("undoes") or ""),
        )

    def line(self) -> str:
        """Return the one-line text form."""
        when = datetime.fromtimestamp(self.at, tz=UTC).isoformat(timespec="seconds")
        target = f" (undoes {self.undoes})" if self.undoes else ""
        return f"{when}  {self.action:<7}  {self.milestone}  by {self.author}{target}: {self.evidence}"


class MilestoneLedger(Protocol):
    """Where entries are kept. It appends and reads; it has no way to change or remove an entry."""

    def ensure(self) -> None:
        """Make the ledger ready to append to."""
        ...

    def append(self, entry: MilestoneEntry) -> None:
        """Append ``entry``."""
        ...

    def entries(self, period: str) -> list[MilestoneEntry]:
        """Return the period's entries, in any order."""
        ...


class MemoryMilestoneLedger:
    """The entries in process, as an immutable tuple that only :meth:`append` extends."""

    def __init__(self) -> None:
        """Start empty."""
        self._entries: tuple[MilestoneEntry, ...] = ()

    def ensure(self) -> None:
        """Nothing to prepare in process."""

    def append(self, entry: MilestoneEntry) -> None:
        """Append ``entry``; an entry id already present is refused."""
        if any(e.entry_id == entry.entry_id for e in self._entries):
            msg = f"milestone entry {entry.entry_id} is already in the ledger; entries are never rewritten"
            raise MilestoneError(msg)
        self._entries = (*self._entries, entry)

    def entries(self, period: str) -> list[MilestoneEntry]:
        """Return the period's entries in append order."""
        return [e for e in self._entries if e.period == period]


def ordered(entries: Iterable[MilestoneEntry]) -> list[MilestoneEntry]:
    """Return ``entries`` in ledger order: by time, then by entry id."""
    return sorted(entries, key=lambda e: (e.at, e.entry_id))


def standing(entries: Iterable[MilestoneEntry]) -> dict[str, MilestoneEntry]:
    """Return each milestone that stands, mapped to the declaration that made it stand.

    A declaration makes its milestone stand; an undo whose ``undoes`` is that declaration cancels it, wherever it falls
    in time (the undo names its target, so clock skew between declarers cannot cancel the wrong one). A cancelled
    declaration that is later in ledger order than the one standing removes it: undoing the latest declaration closes
    the gate however many uncancelled declarations came before it (fail closed). :func:`declare` stamps a new
    declaration after every entry already recorded for its milestone, so a declaration made after an undo is never
    ordered before the declaration that was cancelled.
    """
    found = ordered(entries)
    cancelled = {e.undoes for e in found if e.action == UNDO}
    current: dict[str, MilestoneEntry] = {}
    for entry in found:
        if entry.action != DECLARE:
            continue
        if entry.entry_id in cancelled:
            current.pop(entry.milestone, None)
        else:
            current[entry.milestone] = entry
    return current


@dataclass(frozen=True)
class LedgerWrite:
    """What :func:`declare` or :func:`undo` appends (``applied``: whether it was written)."""

    entry: MilestoneEntry
    applied: bool

    def to_dict(self) -> dict[str, object]:
        """Return the JSON form."""
        return {"entry": self.entry.to_dict(), "applied": self.applied}

    def lines(self) -> list[str]:
        """Return the text form: the entry, then whether it was written."""
        return [self.entry.line(), "applied" if self.applied else "preview only; pass --apply to write"]


def _now(now: float | None) -> float:
    return time.time() if now is None else now


def declare(  # noqa: PLR0913 - the ledger, the milestone and the declarer's inputs
    ledger: MilestoneLedger,
    period: str,
    milestone: str,
    *,
    author: str,
    evidence: str,
    apply: bool = False,
    now: float | None = None,
) -> LedgerWrite:
    """Declare ``milestone`` for ``period``; a milestone that already stands is refused."""
    held = standing(ledger.entries(period)).get(milestone)
    if held is not None:
        msg = f"milestone {milestone} already stands for period {period} (entry {held.entry_id}, by {held.author})"
        raise MilestoneError(msg)
    at = _now(now)
    seen = [e.at for e in ledger.entries(period) if e.milestone == milestone]
    if seen and at <= max(seen):
        at = math.nextafter(max(seen), math.inf)
    entry = MilestoneEntry(period, milestone, DECLARE, author, at, evidence, uuid.uuid4().hex)
    return _write(ledger, entry, apply=apply)


def undo(  # noqa: PLR0913 - the ledger, the milestone and the declarer's inputs
    ledger: MilestoneLedger,
    period: str,
    milestone: str,
    *,
    author: str,
    reason: str,
    apply: bool = False,
    now: float | None = None,
) -> LedgerWrite:
    """Cancel the standing declaration of ``milestone`` by appending an undo; a milestone not standing is refused."""
    held = standing(ledger.entries(period)).get(milestone)
    if held is None:
        msg = f"milestone {milestone} does not stand for period {period}; there is nothing to undo"
        raise MilestoneError(msg)
    entry = MilestoneEntry(period, milestone, UNDO, author, _now(now), reason, uuid.uuid4().hex, undoes=held.entry_id)
    return _write(ledger, entry, apply=apply)


def _write(ledger: MilestoneLedger, entry: MilestoneEntry, *, apply: bool) -> LedgerWrite:
    if apply:
        ledger.ensure()
        ledger.append(entry)
    return LedgerWrite(entry, applied=apply)


@dataclass(frozen=True)
class MilestoneGate:
    """The milestones a stage requires for ``period``, read from ``ledger``."""

    ledger: MilestoneLedger
    period: str
    required: tuple[str, ...]

    def __post_init__(self) -> None:
        """Refuse a blank period or milestone name."""
        if not self.period.strip() or not all(m.strip() for m in self.required):
            msg = "a milestone gate needs a period and non-blank milestone names"
            raise MilestoneError(msg)

    def missing(self) -> list[str]:
        """Return the required milestones that do not stand, in the declared order."""
        if not self.required:
            return []
        found = standing(self.ledger.entries(self.period))
        return [m for m in dict.fromkeys(self.required) if m not in found]

    def require(self) -> None:
        """Raise :class:`MilestonesMissingError` naming every missing milestone; return when all stand."""
        missing = self.missing()
        if missing:
            raise MilestonesMissingError(self.period, missing)
