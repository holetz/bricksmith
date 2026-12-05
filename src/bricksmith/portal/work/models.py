"""Normalized work-source records, independent of quenching internals."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any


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


@dataclass(frozen=True)
class Task:
    """One checkbox of a spec's `## Tasks` section."""

    checked: bool
    text: str


@dataclass(frozen=True)
class SpecDetail:
    """One spec with its section states and tasks."""

    summary: SpecSummary
    sections: Mapping[str, str] = field(default_factory=dict)
    tasks: tuple[Task, ...] = ()
    ready: bool = False
    missing: tuple[str, ...] = ()
    approved: bool = False


@dataclass(frozen=True)
class Progress:
    done: int = 0
    total: int = 0
    blocked: int = 0
    ready: int = 0


@dataclass(frozen=True)
class EpicMember:
    label: str
    title: str
    spec: str | None = None
    group: int | None = None
    status: str | None = None
    after: tuple[str, ...] = ()
    waiting_on: tuple[str, ...] = ()
    stage: str | None = None


@dataclass(frozen=True)
class Epic:
    summary: SpecSummary
    groups: tuple[str, ...] = ()
    members: tuple[EpicMember, ...] = ()
    progress: Progress = field(default_factory=Progress)
    critical_path: tuple[str, ...] = ()


@dataclass(frozen=True)
class ScheduleNode:
    id: str
    start: str | None = None
    target: str | None = None
    end: str | None = None
    critical: bool = False


@dataclass(frozen=True)
class Schedule:
    nodes: tuple[ScheduleNode, ...] = ()
    critical_path: tuple[str, ...] = ()


@dataclass(frozen=True)
class WaitingItem:
    """Something that needs a person: an approval or a decision."""

    spec: str
    kind: str
    reason: str


@dataclass(frozen=True)
class ActivityEvent:
    id: str
    at: str
    kind: str
    spec: str
    actor: str | None = None
    fields: tuple[str, ...] = ()


@dataclass(frozen=True)
class WriteResult:
    ok: bool
    spec_id: str | None = None
    detail: Mapping[str, Any] = field(default_factory=dict)


def as_str(value: Any) -> str | None:
    """`None` stays `None`; everything else becomes its string form."""
    return None if value is None else str(value)
