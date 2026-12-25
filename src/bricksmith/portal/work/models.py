"""Normalized work-source records, independent of quenching internals."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping


@dataclass(frozen=True)
class SpecSummary:
    """One spec as a list row."""

    id: str
    title: str
    phase: str = "plans"
    stage: str | None = None
    stage_derived: bool = False
    epic: str | None = None
    is_epic: bool = False
    records: tuple[str, ...] = ()
    rank: int | None = None
    claim: str | None = None
    complexity: str | None = None
    assignee: str | None = None
    tags: tuple[str, ...] = ()
    #: The declared owner and team, and the written target date. ``None`` means the source gave none.
    owner: str | None = None
    team: str | None = None
    target: str | None = None
    #: Days since the spec was created; ``None`` when the source gave none.
    age_days: int | None = None
    #: The boxes of ``## Tasks``. ``None`` with ``tasks_unread`` empty means nobody asked (an archived row).
    checked: int | None = None
    total: int | None = None
    blocked: int | None = None
    #: Why the boxes could not be counted: not a zero.
    tasks_unread: str = ""

    @property
    def stuck(self) -> bool:
        """Tell whether it is blocked: its stage says so, or a task is. An epic's boxes speak of its members."""
        return self.stage == "blocked" or bool(self.blocked and not self.is_epic)


@dataclass(frozen=True)
class Task:
    """One checkbox of a spec's `## Tasks` section."""

    checked: bool
    text: str
    blocked: bool = False
    #: The sha of the commit the store records for the task, or ``""``.
    commit: str = ""


@dataclass(frozen=True)
class SpecDetail:
    """One spec with its section states and tasks."""

    summary: SpecSummary
    sections: Mapping[str, str] = field(default_factory=dict)
    tasks: tuple[Task, ...] = ()
    ready: bool = False
    missing: tuple[str, ...] = ()
    approved: bool = False
    bodies: Mapping[str, str] = field(default_factory=dict)
    record_values: Mapping[str, Any] = field(default_factory=dict)
    #: The written sections whose text could not be read, each with the reason.
    unread: Mapping[str, str] = field(default_factory=dict)
    #: Why the commits of the tasks could not be read (empty: they were read).
    commits_unread: str = ""


@dataclass(frozen=True)
class Progress:
    """Done, total, blocked and ready counts of an epic."""

    done: int = 0
    total: int = 0
    blocked: int = 0
    ready: int = 0


@dataclass(frozen=True)
class EpicMember:
    """One `## Tasks` item of an epic, with its dependency edges."""

    label: str
    title: str
    spec: str | None = None
    group: int | None = None
    status: str | None = None
    after: tuple[str, ...] = ()
    waiting_on: tuple[str, ...] = ()
    stage: str | None = None
    #: The member's own boxes and age, when read; ``tasks_unread`` says why its blocked boxes are not known.
    checked: int | None = None
    total: int | None = None
    age_days: int | None = None
    tasks_unread: str = ""


@dataclass(frozen=True)
class Epic:
    """A composite spec: groups, members and progress."""

    summary: SpecSummary
    groups: tuple[str, ...] = ()
    members: tuple[EpicMember, ...] = ()
    progress: Progress = field(default_factory=Progress)
    critical_path: tuple[str, ...] = ()


@dataclass(frozen=True)
class ScheduleNode:
    """One spec on the derived schedule."""

    id: str
    start: str | None = None
    target: str | None = None
    end: str | None = None
    critical: bool = False
    title: str = ""
    phase: str = "plans"
    depends_on: tuple[str, ...] = ()
    slip_days: int = 0


@dataclass(frozen=True)
class Schedule:
    """Derived dates and the critical path; ``unread`` says why there are none to read (empty: they were read)."""

    nodes: tuple[ScheduleNode, ...] = ()
    critical_path: tuple[str, ...] = ()
    unread: str = ""


@dataclass(frozen=True)
class WaitingItem:
    """Something that needs a person: an approval or a decision."""

    spec: str
    kind: str
    reason: str


@dataclass(frozen=True)
class ActivityEvent:
    """One store event."""

    id: str
    at: str
    kind: str
    spec: str
    actor: str | None = None
    fields: tuple[str, ...] = ()


@dataclass(frozen=True)
class Delivery:
    """One spec closed as done: the local day it was archived and, when the store says, the day it was created."""

    spec: str
    delivered: str
    created: str | None = None
    tags: tuple[str, ...] = ()


@dataclass(frozen=True)
class Deliveries:
    """The specs delivered since a day; ``unread`` says why none could be read (empty: they were read).

    ``untold`` counts the archived specs whose outcome could not be read, ``skipped`` the stored lines that are not
    events, and ``cut`` says the older events were left out. Any of them makes a count over ``items`` a floor.
    """

    items: tuple[Delivery, ...] = ()
    untold: int = 0
    skipped: int = 0
    cut: bool = False
    unread: str = ""


@dataclass(frozen=True)
class WriteResult:
    """The outcome of a write that the store accepted."""

    ok: bool
    spec_id: str | None = None
    detail: Mapping[str, Any] = field(default_factory=dict)


def first_person(row: Mapping[str, Any]) -> str | None:
    """Return the `owner`, else the first of `assignees` (a list or a comma-separated string), else `None`."""
    owner = row.get("owner")
    if owner:
        return str(owner)
    people = row.get("assignees")
    if isinstance(people, str):
        people = [p.strip() for p in people.split(",")]
    found = [str(p) for p in people or () if p]
    return found[0] if found else None


def complexity_of(row: Mapping[str, Any]) -> str | None:
    """Return the `priority.complexity` of a row, or `None`."""
    priority = row.get("priority")
    return as_str(priority.get("complexity")) if isinstance(priority, dict) else None


def claim_of(row: Mapping[str, Any]) -> str | None:
    """Return who holds the live claim of a row (a name, or a lease with ``label`` and ``holder``), or `None`."""
    claim = row.get("claim")
    if not isinstance(claim, dict):
        return as_str(claim)
    if not claim.get("live", True):
        return None
    return as_str(claim.get("label")) or str(claim.get("holder") or "unknown").partition(":")[0]


def tags_of(row: Mapping[str, Any]) -> tuple[str, ...]:
    """Return the `tags` of a row as strings (a list or a comma-separated string)."""
    tags = row.get("tags")
    if isinstance(tags, str):
        tags = tags.split(",")
    return tuple(str(t).strip() for t in tags or () if str(t).strip())


def counts_in(tasks: Iterable[Task]) -> dict[str, int]:
    """Return how many of ``tasks`` are checked and blocked, and how many there are."""
    found = list(tasks)
    return {
        "checked": sum(t.checked for t in found),
        "blocked": sum(t.blocked for t in found),
        "total": len(found),
    }


def as_str(value: object) -> str | None:
    """`None` stays `None`; everything else becomes its string form."""
    return None if value is None else str(value)


def waiting_in(specs: Iterable[SpecSummary]) -> list[WaitingItem]:
    """Return what needs a person among ``specs``: an approval of a ready one, a decision on a blocked one."""
    items: list[WaitingItem] = []
    for s in specs:
        if s.phase != "plans":
            continue
        if s.stage == "ready" and "spec:approved" not in s.records:
            items.append(WaitingItem(s.id, "approval", "ready and not approved"))
        elif s.stuck:
            items.append(WaitingItem(s.id, "decision", "blocked and needs a decision"))
    return items
