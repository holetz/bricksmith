"""One verdict on an epic, shared by every screen that names one: blocked, slipping, late, done or on track.

Pure: the members, the schedule and today come from the caller. An epic is *late* when it is not finished and its
target, its own end or the last date of its specs is behind today, or when its dates end after its target. It is on
track only when its dates were read and say so (docs/standards/design/read-outcomes.md).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from bricksmith.portal.work.models import EpicMember, Schedule, ScheduleNode

BUILDING = ("approved", "executing")  # the stages that count as in progress
KINDS = ("done", "building", "open", "blocked")


def day(value: str | None) -> str | None:
    """Return ``value`` when it is an ISO calendar date, else ``None`` (an unreadable date is no date)."""
    if not value:
        return None
    try:
        date.fromisoformat(str(value)[:10])
    except ValueError:
        return None
    return str(value)[:10]


@dataclass(frozen=True)
class Span:
    """The dated extent of one schedule node."""

    start: str
    end: str
    milestone: bool


def span(node: ScheduleNode) -> Span | None:
    """Return the bar of ``node`` from its own dates, or ``None`` when it has none."""
    start, target, end = day(node.start), day(node.target), day(node.end)
    first, last = start or target or end, end or target or start
    if first is None or last is None:
        return None
    first, last = min(first, last), max(first, last)
    return Span(first, last, milestone=start is None and end is None)


def blocked(member: EpicMember) -> bool:
    """Tell whether a member is stuck: a blocked task of its own, or a member it waits on."""
    return "blocked" in (member.stage, member.status) or bool(member.waiting_on)


def kind_of(member: EpicMember) -> str:
    """Return one of ``KINDS``: a member counts once, done before blocked before in progress."""
    if member.status == "done":
        return "done"
    if blocked(member):
        return "blocked"
    return "building" if member.stage in BUILDING else "open"


def counts_of(members: Sequence[EpicMember]) -> dict[str, int]:
    """Return how many members are of each kind, and in all."""
    kinds = [kind_of(m) for m in members]
    return {**{k: kinds.count(k) for k in KINDS}, "total": len(members)}


def specs_word(n: int) -> str:
    """Return ``1 spec`` or ``n specs``."""
    return f"{n} spec" if n == 1 else f"{n} specs"


@dataclass(frozen=True)
class Dates:
    """What the schedule says of one epic: its target, its declared end, and the first and last date of its specs.

    ``undated`` counts the unfinished specs without a date and ``unread`` says why no date could be read. ``own_end``
    can be later than ``end``: the schedule never derives it from the members.
    """

    start: str = ""
    end: str = ""
    target: str | None = None
    own_end: str | None = None
    undated: int = 0
    unread: str = ""


def dates_of(epic_id: str, members: Sequence[EpicMember], schedule: Schedule) -> Dates:
    """Collect the dates of an epic and its members from the schedule."""
    nodes = {n.id: n for n in schedule.nodes}
    spans = [(m, span(nodes[m.spec]) if m.spec in nodes else None) for m in members]
    dated = [found for _, found in spans if found is not None]
    own = nodes.get(epic_id)
    return Dates(
        start=min((s.start for s in dated), default=""),
        end=max((s.end for s in dated), default=""),
        target=day(own.target) if own else None,
        own_end=day(own.end) if own else None,
        undated=sum(1 for m, found in spans if found is None and m.status != "done"),
        unread=schedule.unread,
    )


def _overrun(dates: Dates) -> str:
    """Say which date is after the target, or ``""``."""
    last = max(dates.end, dates.own_end or "")
    if not dates.target or last <= dates.target:
        return ""
    return f"{'specs end' if last == dates.end else 'the epic ends'} {last}, after the target {dates.target}"


def _lateness(dates: Dates, today: str) -> str:
    """Say in which date an unfinished epic is late, or ``""``: a target behind today comes first."""
    if dates.target and dates.target < today:
        return f"the target {dates.target} has passed"
    if overrun := _overrun(dates):
        return overrun
    if dates.own_end and dates.own_end < today:
        return f"the end of the epic {dates.own_end} has passed"
    if dates.end and dates.end < today:
        return f"the last date of its specs {dates.end} has passed"
    return ""


def past_target(counts: Mapping[str, int], dates: Dates, today: date) -> bool:
    """Tell whether an epic is past its target, whatever its word: it ends after it, or is unfinished past it."""
    finished = bool(counts["total"]) and counts["done"] == counts["total"]
    return bool(_overrun(dates)) or bool(dates.target and dates.target < today.isoformat() and not finished)


def health(counts: Mapping[str, int], slipping: Sequence[int], dates: Dates, today: date) -> dict[str, str]:
    """Return an epic's state in one word, its tone and the reason; ``slipping`` holds each spec's days."""
    total, stuck = counts["total"], counts["blocked"]
    late = _lateness(dates, today.isoformat())
    if not total:
        key, tone, label, reasons = "empty", "neutral", "No specs", ["it lists no specs", late]
    elif counts["done"] == total:
        key, tone, label, reasons = "done", "ok", "Done", ["every spec is done", _overrun(dates)]
    elif slipping:
        key, tone, label = "slipping", "critical", "Slipping"
        reasons = [
            f"{specs_word(len(slipping))} slipping, up to {max(slipping)} days",
            f"{stuck} blocked" if stuck else "",
            late,
        ]
    elif stuck:
        key, tone, label, reasons = "blocked", "attention", "Blocked", [f"{stuck} of {specs_word(total)} blocked", late]
    elif late:
        label = "Past target" if past_target(counts, dates, today) else "Late"
        key, tone, reasons = "late", "attention", [late]
    elif dates.unread:
        key, tone, label, reasons = "unread", "neutral", "Not known", [dates.unread]
    elif not dates.end:
        key, tone, label, reasons = "undated", "neutral", "No dates", ["no spec has a date"]
    else:
        without = f"{specs_word(dates.undated)} without a date" if dates.undated else ""
        key, tone, label, reasons = "clear", "ok", "On track", ["nothing blocked, late or slipping", without]
    return {"key": key, "tone": tone, "label": label, "reason": "; ".join(r for r in reasons if r)}


def slips_of(members: Sequence[EpicMember], schedule: Schedule) -> list[int]:
    """Return the days each unfinished member slips, those that do."""
    days = {n.id: n.slip_days for n in schedule.nodes}
    return [d for m in members if m.status != "done" and (d := days.get(m.spec or "", 0)) > 0]


def epic_health(epic_id: str, members: Sequence[EpicMember], schedule: Schedule, today: date) -> dict[str, str]:
    """Return the verdict on an epic from its members and the schedule, the same on every screen."""
    return health(counts_of(members), slips_of(members, schedule), dates_of(epic_id, members, schedule), today)
