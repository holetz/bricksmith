"""Description provenance: ``reviewed`` and ``verified_against`` stamps, and the check that lets them expire."""

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from bricksmith.registry.checks import _Add
    from bricksmith.registry.model import Registry

VERIFIED = "verified"
STALE = "stale"
UNVERIFIABLE = "unverifiable"
REVIEWED = "reviewed"
UNSTAMPED = "unstamped"

_LOCATION = re.compile(r"(?P<commit>[0-9a-fA-F]{7,40}):(?P<path>[^:]+)(?::(?P<start>\d+)-(?P<end>\d+))?")


@dataclass(frozen=True)
class Location:
    """Code a description was checked against: a commit, a repository path and optionally 1-based inclusive lines."""

    commit: str
    path: str
    start: int | None = None
    end: int | None = None


def parse_location(text: str) -> Location:
    """Parse ``<commit>:<path>`` or ``<commit>:<path>:<start>-<end>``; raise ``ValueError`` when malformed."""
    match = _LOCATION.fullmatch(text.strip())
    if match is None:
        msg = f"'{text}' is not <commit>:<path> or <commit>:<path>:<start>-<end>"
        raise ValueError(msg)
    path = PurePosixPath(match["path"])
    if path.is_absolute() or ".." in path.parts:
        msg = f"path '{match['path']}' must be relative to the repository root"
        raise ValueError(msg)
    start = int(match["start"]) if match["start"] else None
    end = int(match["end"]) if match["end"] else None
    if start is not None and end is not None and not 1 <= start <= end:
        msg = f"line range {start}-{end} must be 1-based and ascending"
        raise ValueError(msg)
    return Location(match["commit"], match["path"], start, end)


def _slice(data: bytes, location: Location) -> list[bytes]:
    lines = data.replace(b"\r\n", b"\n").split(b"\n")
    if location.start is None or location.end is None:
        return lines
    return lines[location.start - 1 : location.end]


def _committed(root: Path, location: Location) -> bytes | None:
    """Content of the cited path at the stamped commit, or None when git cannot give it."""
    try:
        result = subprocess.run(  # noqa: S603 - fixed arguments; the commit is hex-only by `parse_location`
            ["git", "-C", str(root), "show", f"{location.commit}:{location.path}"],  # noqa: S607
            capture_output=True,
            check=False,
        )
    except OSError:
        return None
    return result.stdout if result.returncode == 0 else None


def location_state(root: Path, location: Location) -> tuple[str, str]:
    """Return ``(state, detail)``: ``verified`` when the cited code is unchanged, ``stale`` when it changed."""
    before = _committed(root, location)
    if before is None:
        return UNVERIFIABLE, f"git cannot show {location.path} at {location.commit}"
    target = root / location.path
    if not target.is_file():
        return STALE, f"{location.path} no longer exists (stamped at {location.commit})"
    if _slice(before, location) != _slice(target.read_bytes(), location):
        return STALE, f"the cited code in {location.path} changed since {location.commit}"
    return VERIFIED, ""


@dataclass(frozen=True)
class EntryProvenance:
    """The provenance of one description: its stamps and the state they resolve to."""

    subject: str
    reviewed: str
    verified_against: str
    state: str
    detail: str = ""

    def to_dict(self) -> dict[str, str]:
        """Return the JSON form."""
        return {
            "subject": self.subject,
            "state": self.state,
            "reviewed": self.reviewed,
            "verified_against": self.verified_against,
            "detail": self.detail,
        }


def _stamped(registry: Registry) -> list[tuple[str, str, str]]:
    """``(subject, reviewed, verified_against)`` of every entry that carries a description."""
    out: list[tuple[str, str, str]] = []
    for name, column in registry.columns.items():
        if column.description.strip():
            out.append((f"column:{name}", column.reviewed, column.verified_against))
    for table, spec in registry.tables.items():
        if spec.description.strip():
            out.append((f"table:{table}", spec.reviewed, spec.verified_against))
        for name, override in spec.columns.items():
            resolved = registry.resolve(table, name)
            stamped = {"description", "reviewed", "verified_against"} & set(override)
            if resolved is not None and stamped and resolved.description.strip():
                out.append((f"{table}.{name}", override.get("reviewed", ""), override.get("verified_against", "")))
    return out


def evaluate(registry: Registry, root: Path) -> list[EntryProvenance]:
    """Resolve the state of every described entry against the repository at ``root``."""
    cache: dict[str, tuple[str, str]] = {}
    entries: list[EntryProvenance] = []
    for subject, reviewed, verified in _stamped(registry):
        if verified:
            if verified not in cache:
                cache[verified] = location_state(root, parse_location(verified))
            state, detail = cache[verified]
        else:
            state, detail = (REVIEWED, "") if reviewed else (UNSTAMPED, "")
        entries.append(EntryProvenance(subject, reviewed, verified, state, detail))
    return sorted(entries, key=lambda e: e.subject)


def provenance_findings(registry: Registry, root: Path, add: _Add) -> None:
    """Record ``provenance.stale`` and ``provenance.unverifiable`` for the stamps that no longer hold."""
    for entry in evaluate(registry, root):
        if entry.state == STALE:
            add(
                "provenance.stale",
                entry.subject,
                f"{entry.subject}: {entry.detail}; check the description",
                "provenance",
            )
        elif entry.state == UNVERIFIABLE:
            add("provenance.unverifiable", entry.subject, f"{entry.subject}: {entry.detail}", "provenance")


@dataclass(frozen=True)
class Coverage:
    """How much of the registry's descriptions carry provenance."""

    entries: tuple[EntryProvenance, ...]

    def counts(self) -> dict[str, int]:
        """Entries per state, every state present."""
        states = (VERIFIED, STALE, UNVERIFIABLE, REVIEWED, UNSTAMPED)
        return {state: sum(1 for e in self.entries if e.state == state) for state in states}

    def to_dict(self) -> dict[str, object]:
        """Return the JSON form."""
        total = len(self.entries)
        verified = self.counts()[VERIFIED]
        return {
            "total": total,
            "counts": self.counts(),
            "verified_percent": round(100 * verified / total, 1) if total else 0.0,
            "entries": [e.to_dict() for e in self.entries],
        }

    def to_text(self) -> str:
        """One line per entry, then the totals."""
        lines = [f"{e.state:12} {e.subject}" + (f"  {e.detail}" if e.detail else "") for e in self.entries]
        counts = ", ".join(f"{n} {state}" for state, n in self.counts().items())
        lines.append(f"{len(self.entries)} descriptions: {counts}")
        return "\n".join(lines)


def coverage(registry: Registry, root: Path) -> Coverage:
    """Build the coverage report of ``registry`` against the repository at ``root``."""
    return Coverage(tuple(evaluate(registry, root)))
