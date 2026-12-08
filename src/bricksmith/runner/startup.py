"""How long a queue worker takes to start, by phase: the worker record, and the report built from the run log.

A worker passes through four instants, in epoch seconds: it is *submitted* to compute, the compute is *ready* (the
process began), its *environment is installed* (imports and dependencies done) and it makes its *first claim* on the
queue. :class:`WorkerStartup` holds them with the worker's id and class; any instant may be unknown. The submitter
knows the first, the entrypoint the next two (:meth:`WorkerStartup.from_environ` reads them from ``BRICKSMITH_WORKER_*``
variables) and :func:`bricksmith.runner.queue.run_worker` stamps the last, then emits one ``worker_started`` event into
the run log with the record as its ``fields``.

:meth:`WorkerStartup.phases` gives the three intervals and the total; an interval whose two instants are not both known
is absent. The run log is the record: the same events rebuild every worker's startup, so a report reproduces from it.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping

#: The default worker class, as the queue and the simulator name it.
DEFAULT_CLASS = "default"
#: The intervals of a startup: allocation of compute, environment install, the wait for a first claim, and the sum.
PHASES = ("submit_to_ready", "ready_to_installed", "installed_to_claim", "total")
#: The environment variables a submitter or entrypoint sets, one per instant it knows.
ENV_SUBMITTED = "BRICKSMITH_WORKER_SUBMITTED"
ENV_COMPUTE_READY = "BRICKSMITH_WORKER_COMPUTE_READY"
ENV_ENV_INSTALLED = "BRICKSMITH_WORKER_ENV_INSTALLED"
_INSTANTS = ("submitted", "compute_ready", "environment_installed", "first_claim")


@dataclass(frozen=True)
class WorkerStartup:
    """One worker's startup instants in epoch seconds; ``None`` is an instant nobody recorded."""

    worker_id: str
    worker_class: str = DEFAULT_CLASS
    submitted: float | None = None
    compute_ready: float | None = None
    environment_installed: float | None = None
    first_claim: float | None = None

    def phases(self) -> dict[str, float | None]:
        """Return each phase in seconds; one whose endpoints are not both known is ``None``."""
        return {
            "submit_to_ready": _between(self.submitted, self.compute_ready),
            "ready_to_installed": _between(self.compute_ready, self.environment_installed),
            "installed_to_claim": _between(self.environment_installed, self.first_claim),
            "total": _between(self.submitted, self.first_claim),
        }

    def claimed(self, at: float) -> WorkerStartup:
        """Return the record with its first claim at ``at``."""
        return replace(self, first_claim=at)

    def to_dict(self) -> dict[str, str | float]:
        """Return the JSON form: the ids and the instants that are known."""
        data: dict[str, str | float] = {"worker_id": self.worker_id, "worker_class": self.worker_class}
        data.update({name: v for name in _INSTANTS if (v := getattr(self, name)) is not None})
        return data

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> WorkerStartup | None:
        """Rebuild a record from its JSON form; ``None`` when it names no worker. A non-number instant is unknown."""
        worker = data.get("worker_id")
        if not isinstance(worker, str) or not worker:
            return None
        named = data.get("worker_class")
        found = {name: _number(data.get(name)) for name in _INSTANTS}
        return cls(worker, named if isinstance(named, str) and named else DEFAULT_CLASS, **found)

    @classmethod
    def from_environ(
        cls, environ: Mapping[str, str], *, worker_id: str, worker_class: str = DEFAULT_CLASS
    ) -> WorkerStartup:
        """Read the instants a submitter or entrypoint set in ``environ``; an unset or malformed one is unknown."""
        return cls(
            worker_id,
            worker_class,
            submitted=_number(environ.get(ENV_SUBMITTED)),
            compute_ready=_number(environ.get(ENV_COMPUTE_READY)),
            environment_installed=_number(environ.get(ENV_ENV_INSTALLED)),
        )


def _number(value: object) -> float | None:
    """Return ``value`` as a finite number of seconds, or ``None`` when it is not one."""
    if isinstance(value, bool):
        return None
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return number if number == number and abs(number) != float("inf") else None  # noqa: PLR0124 - NaN is not equal to itself


def _between(start: float | None, end: float | None) -> float | None:
    return None if start is None or end is None else end - start


__all__ = [
    "DEFAULT_CLASS", "ENV_COMPUTE_READY", "ENV_ENV_INSTALLED", "ENV_SUBMITTED", "PHASES", "WorkerStartup",
]  # fmt: skip
