"""Per-task time ceilings for queue workers, measured from the run log and raised on every new attempt.

A task's base ceiling is a high percentile of its past successful durations times a factor, but only once the run log
holds at least :attr:`CeilingPolicy.min_samples` of them: one slow sample never sets a ceiling. With fewer samples the
base is the policy's intermediate floor, never the lane's maximum. Every further attempt multiplies the base by the
escalation, so a retry after a timeout gets more time than the attempt it replaces.

:class:`TaskCeilings` holds the measured bases; build it with :meth:`TaskCeilings.from_history` over
:func:`bricksmith.runner.schedule.history_from_runs` and pass it to :func:`bricksmith.runner.queue.run_worker`.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from bricksmith.errors import ValidationError

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence


@dataclass(frozen=True)
class CeilingPolicy:
    """How a task's ceiling is measured, raised and enforced; every value may be overridden by the project."""

    #: Samples a task needs before its percentile sets the ceiling.
    min_samples: int = 3
    #: The percentile of the samples, between 0 and 1 (nearest rank).
    percentile: float = 0.95
    #: The multiple of the percentile.
    factor: float = 3.0
    #: The base ceiling of a task with fewer samples, in seconds.
    floor_seconds: float = 1800.0
    #: The lowest measured base ceiling, in seconds, so a very short task is not killed by jitter.
    minimum_seconds: float = 60.0
    #: The multiple applied to the ceiling on each further attempt.
    escalation: float = 2.0
    #: Attempts a task gets before a timeout fails it.
    max_attempts: int = 3
    #: How long a worker waits for a timed-out task to stop after cancelling it, in seconds.
    stop_grace_seconds: float = 60.0

    def __post_init__(self) -> None:
        """Refuse a policy that cannot bound a task."""
        positive = (self.factor, self.floor_seconds, self.minimum_seconds)
        if (
            self.min_samples < 1
            or not 0 < self.percentile <= 1
            or any(v <= 0 for v in positive)
            or self.escalation < 1
            or self.max_attempts < 1
            or self.stop_grace_seconds < 0
        ):
            msg = (
                "a ceiling policy needs min_samples >= 1, 0 < percentile <= 1, positive factor, floor_seconds and "
                "minimum_seconds, escalation >= 1, max_attempts >= 1 and stop_grace_seconds >= 0"
            )
            raise ValidationError(msg)


def percentile(samples: Sequence[float], fraction: float) -> float:
    """Return the nearest-rank ``fraction`` percentile of ``samples`` (non-empty)."""
    ordered = sorted(samples)
    rank = max(1, math.ceil(fraction * len(ordered)))
    return ordered[rank - 1]


@dataclass(frozen=True)
class TaskCeilings:
    """The base ceiling of each measured task and the policy that raises it per attempt."""

    policy: CeilingPolicy = field(default_factory=CeilingPolicy)
    bases: Mapping[str, float] = field(default_factory=dict)

    @classmethod
    def from_history(cls, history: Mapping[str, Sequence[float]], policy: CeilingPolicy | None = None) -> TaskCeilings:
        """Measure each task with at least ``min_samples`` samples; the others fall back to the floor."""
        chosen = policy or CeilingPolicy()
        bases = {
            task_id: max(chosen.minimum_seconds, percentile(samples, chosen.percentile) * chosen.factor)
            for task_id, samples in history.items()
            if len(samples) >= chosen.min_samples
        }
        return cls(chosen, bases)

    def base(self, task_id: str) -> float:
        """Return the task's first-attempt ceiling in seconds: measured, else the floor."""
        return self.bases.get(task_id, self.policy.floor_seconds)

    def seconds(self, task_id: str, attempt: int) -> float:
        """Return the ceiling of the task's ``attempt`` (1 for the first), escalated once per earlier attempt."""
        if attempt < 1:
            msg = f"an attempt number starts at 1, got {attempt}"
            raise ValidationError(msg)
        return self.base(task_id) * self.policy.escalation ** (attempt - 1)


__all__ = ["CeilingPolicy", "TaskCeilings", "percentile"]
