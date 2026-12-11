"""The routine contract: a function from a context to a result made of findings with stable codes."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path  # noqa: TC003 - a dataclass field annotation
from typing import TYPE_CHECKING, Any

from bricksmith.errors import ValidationError

if TYPE_CHECKING:
    from bricksmith.context import ExecutionContext

OK = "ok"
ATTENTION = "attention"
FAILED = "failed"
UNKNOWN = "unknown"
STATES = (OK, ATTENTION, FAILED, UNKNOWN)
SEVERITIES = ("info", "warning", "critical")


@dataclass(frozen=True)
class RoutineFinding:
    """One thing a routine found: a stable code, how bad it is, what it is about and the detail."""

    code: str
    severity: str
    subject: str
    detail: str

    def __post_init__(self) -> None:
        """Validate the severity."""
        if self.severity not in SEVERITIES:
            msg = f"finding severity must be one of {', '.join(SEVERITIES)}, got {self.severity!r}"
            raise ValidationError(msg)

    def to_dict(self) -> dict[str, str]:
        """Return the serializable form."""
        return {"code": self.code, "detail": self.detail, "severity": self.severity, "subject": self.subject}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> RoutineFinding:
        """Rebuild a finding from :meth:`to_dict`."""
        return cls(str(data["code"]), str(data["severity"]), str(data["subject"]), str(data["detail"]))


@dataclass(frozen=True)
class RoutineResult:
    """What a routine returns: ``ok``, ``attention`` (findings, none blocking), ``failed`` or ``unknown``."""

    state: str
    findings: tuple[RoutineFinding, ...] = ()
    artifacts: tuple[str, ...] = ()
    summary: str = ""

    def __post_init__(self) -> None:
        """Validate the state."""
        if self.state not in STATES:
            msg = f"routine state must be one of {', '.join(STATES)}, got {self.state!r}"
            raise ValidationError(msg)

    def to_dict(self) -> dict[str, Any]:
        """Return the serializable form."""
        return {
            "artifacts": list(self.artifacts),
            "findings": [f.to_dict() for f in self.findings],
            "state": self.state,
            "summary": self.summary,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> RoutineResult:
        """Rebuild a result from :meth:`to_dict`."""
        return cls(
            str(data["state"]),
            tuple(RoutineFinding.from_dict(f) for f in data.get("findings", ())),
            tuple(str(a) for a in data.get("artifacts", ())),
            str(data.get("summary", "")),
        )


def utc_now() -> datetime:
    """Return the current UTC time."""
    return datetime.now(UTC)


@dataclass(frozen=True)
class RoutineContext:
    """What a routine may read: the project root, the optional execution context, its options and the clock."""

    root: Path
    execution: ExecutionContext | None = None
    options: Mapping[str, Any] = field(default_factory=dict)
    clock: Callable[[], datetime] = utc_now


Routine = Callable[[RoutineContext], RoutineResult]
