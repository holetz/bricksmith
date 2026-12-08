"""How long a queue worker takes to start, by phase: the worker record, and the report built from the run log.

A worker passes through four instants, in epoch seconds: it is *submitted* to compute, the compute is *ready* (the
process began), its *environment is installed* (imports and dependencies done) and it makes its *first claim* on the
queue. :class:`WorkerStartup` holds them with the worker's id and class; any instant may be unknown. The submitter
knows the first, the entrypoint the next two (:meth:`WorkerStartup.from_environ` reads them from ``BRICKSMITH_WORKER_*``
variables) and :func:`bricksmith.runner.queue.run_worker` stamps the last, then emits one ``worker_started`` event into
the run log with the record as its ``fields``.

:meth:`WorkerStartup.phases` gives the three intervals and the total; an interval whose two instants are not both known
is absent. The run log is the record: the same events rebuild every worker's startup, so a report reproduces from it.

:func:`read_worker_startups` reads the ``worker_started`` events of a run log store (a line that is not an event is
skipped and counted, never fatal) and :func:`startup_report` gives, per worker class and per phase, the number of
workers measured, the median and the 90th percentile (nearest rank, so always an observed value). A negative interval
(clocks that disagree between the submitter and the worker) is left out of the figures and counted.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, replace
from pathlib import Path
from statistics import median
from typing import TYPE_CHECKING

from bricksmith.ops.events import WORKER_STARTED

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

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


@dataclass(frozen=True)
class StartupLog:
    """The workers a run log's events recorded, and how many lines were not events."""

    workers: tuple[WorkerStartup, ...] = ()
    skipped: int = 0


def parse_worker_startups(lines: Iterable[str], run_id: str | None = None) -> StartupLog:
    """Rebuild the worker records from event lines; ``run_id`` keeps one run's. A line that is no event is counted."""
    workers: list[WorkerStartup] = []
    skipped = 0
    for raw in lines:
        text = raw.strip()
        if not text:
            continue
        try:
            data = json.loads(text)
        except ValueError:
            skipped += 1
            continue
        if not isinstance(data, dict) or not data.get("run_id") or not data.get("kind"):
            skipped += 1
            continue
        if data["kind"] != WORKER_STARTED or (run_id is not None and data["run_id"] != run_id):
            continue
        fields = data.get("fields")
        record = WorkerStartup.from_dict(fields) if isinstance(fields, dict) else None
        if record is not None:
            workers.append(record)
    return StartupLog(tuple(workers), skipped)


def read_worker_startups(path: Path | str, run_id: str | None = None) -> StartupLog:
    """Read the run log store at ``path`` (missing: no workers) and rebuild its worker records."""
    store = Path(path)
    if not store.is_file():
        return StartupLog()
    with store.open(encoding="utf-8") as stream:
        return parse_worker_startups(stream, run_id)


@dataclass(frozen=True)
class PhaseStats:
    """One phase of one class: the workers measured, their median and 90th percentile in seconds."""

    samples: int
    median: float
    p90: float

    def to_dict(self) -> dict[str, float | int]:
        """Return the JSON form."""
        return {"samples": self.samples, "median": self.median, "p90": self.p90}


@dataclass(frozen=True)
class ClassStartup:
    """One worker class: the workers recorded and the statistics of every phase with at least one sample."""

    worker_class: str
    workers: int
    phases: Mapping[str, PhaseStats]

    def to_dict(self) -> dict[str, object]:
        """Return the JSON form."""
        return {
            "worker_class": self.worker_class,
            "workers": self.workers,
            "phases": {name: stats.to_dict() for name, stats in self.phases.items()},
        }


@dataclass(frozen=True)
class StartupReport:
    """Startup by phase per worker class, with the lines skipped and the negative intervals left out."""

    classes: tuple[ClassStartup, ...]
    skipped: int = 0
    negative: int = 0

    def to_dict(self) -> dict[str, object]:
        """Return the JSON form."""
        return {
            "classes": [c.to_dict() for c in self.classes], "skipped": self.skipped, "negative": self.negative,
        }  # fmt: skip

    def lines(self) -> list[str]:
        """Return the text report, one line per class and phase."""
        if not self.classes:
            out = ["no worker startup recorded"]
        else:
            out = []
            for item in self.classes:
                out.append(f"class    {item.worker_class}  workers {item.workers}")
                out += [
                    f"  {name:<19} median {s.median:.1f}s  p90 {s.p90:.1f}s  samples {s.samples}"
                    for name, s in item.phases.items()
                ]
        if self.negative:
            out.append(f"{self.negative} negative interval(s) left out: the clocks of submitter and worker disagree")
        if self.skipped:
            out.append(f"{self.skipped} line(s) of the log were not events")
        return out


def nearest_rank(sorted_values: list[float], fraction: float) -> float:
    """Return the smallest value of ``sorted_values`` not below ``fraction`` of the sample (nearest rank)."""
    rank = max(1, math.ceil(fraction * len(sorted_values)))
    return sorted_values[rank - 1]


def startup_report(workers: Iterable[WorkerStartup], *, skipped: int = 0) -> StartupReport:
    """Return the median and 90th percentile of every phase per worker class, classes in name order."""
    by_class: dict[str, list[WorkerStartup]] = {}
    for record in workers:
        by_class.setdefault(record.worker_class, []).append(record)
    negative = 0
    classes: list[ClassStartup] = []
    for name in sorted(by_class):
        samples: dict[str, list[float]] = {phase: [] for phase in PHASES}
        for record in by_class[name]:
            for phase, seconds in record.phases().items():
                if seconds is None:
                    continue
                if seconds < 0:
                    negative += 1
                else:
                    samples[phase].append(seconds)
        stats = {
            phase: PhaseStats(len(found), float(median(found)), nearest_rank(sorted(found), 0.9))
            for phase, found in samples.items()
            if found
        }
        classes.append(ClassStartup(name, len(by_class[name]), stats))
    return StartupReport(tuple(classes), skipped, negative)


__all__ = [
    "DEFAULT_CLASS", "ENV_COMPUTE_READY", "ENV_ENV_INSTALLED", "ENV_SUBMITTED", "PHASES", "ClassStartup", "PhaseStats",
    "StartupLog", "StartupReport", "WorkerStartup", "nearest_rank", "parse_worker_startups", "read_worker_startups",
    "startup_report",
]  # fmt: skip
