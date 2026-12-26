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


class WorkRefusedError(WorkError):
    """A write refused in the portal's own words, shown as they are: they quote neither the launcher nor the person."""

    def __init__(self, code: str, message: str, status: int = 422) -> None:
        """Keep the code, the sentence to show and the HTTP ``status`` it answers with."""
        super().__init__(code, message)
        self.status = status


class WorkUnknownError(WorkRefusedError):
    """A write whose end nobody knows: the launcher was cut off, or its answer could not be read."""

    def __init__(self, code: str) -> None:
        """Say that it may have been written; ``code`` names what went wrong."""
        text = f"It is not known whether this was written ({code}). Look at the board before you send it again."
        super().__init__(code, text, 504)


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

    def agent_run(self) -> bool | None:
        """Tell whether an agent runs this portal, so no person approves from it; ``None`` when that is not known."""
        ...

    def approve(self, spec_id: str, version: object = None) -> WriteResult:
        """Stamp the human approval of the text ``version`` names, after the ready gate."""
        ...

    def rank(self, spec_id: str, *, before: str | None = None, after: str | None = None) -> WriteResult:
        """Move a spec before or after another; changes rank only, never stage."""
        ...

    def note(self, spec_id: str, text: str) -> WriteResult:
        """Append a discovery line to a spec."""
        ...
