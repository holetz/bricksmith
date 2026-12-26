"""What every session source returns: a :class:`Session`, the :class:`Source` protocol and the :class:`Scan` result.

A scan tells "none found" from "could not be read": a source that did not answer is named in :attr:`Scan.unread`, and a
file or a row that could not be read is counted in :attr:`Scan.skipped`, and a transcript that may be of this project
but names no working folder in :attr:`Scan.unplaced`. A transcript of another folder that is left out is counted in
:attr:`Scan.elsewhere`: it was read, so no count is short for it.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import TYPE_CHECKING, Any, Protocol

from bricksmith.portal.reasons import short_reason

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

STATES = ("active", "idle", "ended")
_SPEC = re.compile(r"(?:plan|spec)/(\d+)")


def spec_of(branch: str) -> str:
    """Return the spec id a branch name carries (``plan/240-x`` → ``240``), or an empty string."""
    found = _SPEC.search(branch)
    return found.group(1) if found else ""


@dataclass(frozen=True)
class Session:
    """One session: where it ran, what it is and what it cost; ``cost`` and the tokens are ``None`` when unknown.

    ``context`` is the tokens in the session's context at its last reply; where a source records it and it is not known,
    ``context_gap`` says why. Both are empty for a source that records totals only.
    """

    harness: str
    id: str
    title: str
    directory: str
    branch: str = ""
    state: str = "ended"
    last_activity: float = 0.0  # epoch seconds
    subagents: int = 0
    tokens: int | None = None
    cost: float | None = None
    url: str = ""
    resume: str = ""
    spec: str = field(default="")
    context: int | None = None
    context_gap: str = ""

    def payload(self) -> dict[str, Any]:
        """Return the session as JSON-able fields."""
        return asdict(self)


@dataclass(frozen=True)
class Unread:
    """A source (its adapter's name) that did not answer, in whole or for one directory, and the one-line reason."""

    source: str
    reason: str


@dataclass
class Scan:
    """The sessions found, what was not read and the transcripts left unplaced or out as of another folder."""

    sessions: list[Session] = field(default_factory=list)
    skipped: int = 0
    unplaced: int = 0
    elsewhere: int = 0
    unread: list[Unread] = field(default_factory=list)

    @property
    def partial(self) -> bool:
        """Whether something was left out, so no count of this scan is whole."""
        return bool(self.unread or self.skipped or self.unplaced)

    def failed(self, source: str, error: Exception) -> None:
        """Name ``source`` as unread, once, with the first reason."""
        if all(u.source != source for u in self.unread):
            self.unread.append(Unread(source, short_reason(error, "sessions")))

    def extend(self, other: Scan) -> None:
        """Add another scan's sessions, skipped count and unread sources."""
        self.sessions.extend(other.sessions)
        self.skipped += other.skipped
        self.unplaced += other.unplaced
        self.elsewhere += other.elsewhere
        self.unread.extend(other.unread)


class Source(Protocol):
    """A session source: read-only and tolerant of drift; data it cannot read is named or counted in the scan."""

    name: str

    def exists(self) -> bool:
        """Return whether the source's storage is present on this machine."""
        ...

    def read(self, roots: Sequence[Path]) -> Scan:
        """Return the sessions whose working directory is one of ``roots`` or under one."""
        ...
