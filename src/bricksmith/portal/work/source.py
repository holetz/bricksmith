"""The `WorkSource` protocol and the errors every source raises."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Protocol, runtime_checkable

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from bricksmith.portal.work.models import (
        ActivityEvent,
        Deliveries,
        Epic,
        Schedule,
        SpecDetail,
        SpecSummary,
        WaitingItem,
        WriteResult,
    )


class WorkError(Exception):
    """A refusal or failure, carrying a stable `code` (the CLI's own when it refused)."""

    def __init__(self, code: str, message: str = "") -> None:
        """Keep the stable `code` and the human `message`."""
        super().__init__(f"{code}: {message}" if message else code)
        self.code = code
        self.message = message


def code_of(error: WorkError) -> str:
    """Return the refusal's code when it reads as one: the launcher sends it, so any other text is not repeated."""
    return error.code if re.fullmatch(r"[a-z0-9]{1,20}(?:-[a-z0-9]{1,20}){0,8}", error.code) else "work-refused"


class WorkConflictError(WorkError):
    """A stale write: the store moved since the caller read it."""


@runtime_checkable
class WorkSource(Protocol):
    """Reads and writes of the project's spec store, in normalized form."""

    def specs(self) -> list[SpecSummary]:
        """Every spec as a list row."""
        ...

    def spec(self, spec_id: str) -> SpecDetail:
        """One spec with its sections and tasks."""
        ...

    def epics(self) -> list[SpecSummary]:
        """List the specs that compose others."""
        ...

    def epic(self, spec_id: str) -> Epic:
        """One composite with its members and progress."""
        ...

    def schedule(self) -> Schedule:
        """Read the derived schedule and critical path."""
        ...

    def tasks_of(self, spec_ids: Sequence[str]) -> dict[str, Mapping[str, int] | None]:
        """Count the boxes of each spec (``checked``, ``total``, ``blocked``); ``None`` for one that was not read."""
        ...

    def waiting(self) -> list[WaitingItem]:
        """List what needs a person."""
        ...

    def activity(self) -> list[ActivityEvent]:
        """Recent store events."""
        ...

    def deliveries(self, since: str) -> Deliveries:
        """Read the specs closed as done since the day ``since``, a local day as the dates of a spec are."""
        ...

    def capture(self, title: str, problem: str) -> WriteResult:
        """Create a spec holding only a problem."""
        ...

    def approve(self, spec_id: str) -> WriteResult:
        """Stamp the human approval after the ready gate."""
        ...

    def rank(self, spec_id: str, *, before: str | None = None, after: str | None = None) -> WriteResult:
        """Move a spec before or after another; changes rank only, never stage."""
        ...

    def note(self, spec_id: str, text: str) -> WriteResult:
        """Append a discovery line to a spec."""
        ...
