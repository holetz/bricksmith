"""What every session source returns: a :class:`Session`, the :class:`Source` protocol and the :class:`Scan` result."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import TYPE_CHECKING, Any, Protocol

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
    """One session: where it ran, what it is and what it cost; ``cost`` and the tokens are ``None`` when unknown."""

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

    def payload(self) -> dict[str, Any]:
        """Return the session as JSON-able fields."""
        return asdict(self)


@dataclass
class Scan:
    """The sessions found and how many sources (files or rows) could not be read."""

    sessions: list[Session] = field(default_factory=list)
    skipped: int = 0

    def extend(self, other: Scan) -> None:
        """Add another scan's sessions and skipped count."""
        self.sessions.extend(other.sessions)
        self.skipped += other.skipped


class Source(Protocol):
    """A session source: read-only, tolerant of drift, never raises for unreadable data."""

    name: str

    def exists(self) -> bool:
        """Return whether the source's storage is present on this machine."""
        ...

    def read(self, roots: Sequence[Path]) -> Scan:
        """Return the sessions whose working directory is one of ``roots`` or under one."""
        ...
