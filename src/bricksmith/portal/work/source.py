"""The `WorkSource` protocol and the errors every source raises."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from bricksmith.portal.work.models import (
    ActivityEvent,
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
        super().__init__(f"{code}: {message}" if message else code)
        self.code = code
        self.message = message


class WorkConflict(WorkError):
    """A stale write: the store moved since the caller read it."""


@runtime_checkable
class WorkSource(Protocol):
    """Reads and writes of the project's spec store, in normalized form."""

    def specs(self) -> list[SpecSummary]: ...

    def spec(self, spec_id: str) -> SpecDetail: ...

    def epics(self) -> list[SpecSummary]: ...

    def epic(self, spec_id: str) -> Epic: ...

    def schedule(self) -> Schedule: ...

    def waiting(self) -> list[WaitingItem]: ...

    def activity(self) -> list[ActivityEvent]: ...

    def capture(self, title: str, problem: str) -> WriteResult: ...

    def approve(self, spec_id: str) -> WriteResult: ...

    def rank(
        self, spec_id: str, *, before: str | None = None, after: str | None = None
    ) -> WriteResult: ...

    def note(self, spec_id: str, text: str) -> WriteResult: ...
