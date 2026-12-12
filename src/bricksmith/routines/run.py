"""Run a routine: call it, turn any exception into ``unknown``, append one ledger line and deliver the alerts."""

from __future__ import annotations

import importlib.metadata
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from bricksmith.routines.ledger import LedgerEntry
from bricksmith.routines.model import ATTENTION, OK, SEVERITIES, UNKNOWN, RoutineFinding, RoutineResult
from bricksmith.routines.registry import load_routine

if TYPE_CHECKING:
    from collections.abc import Callable

    from bricksmith.ops.notify import AlertNotifier, DeliveryRecord
    from bricksmith.routines.config import RoutineSpec
    from bricksmith.routines.ledger import LedgerStore
    from bricksmith.routines.model import Routine, RoutineContext

SUCCESS_STATES = (OK, ATTENTION)
ERROR_CODE = "RT001"
#: A scheduler may fire earlier than the previous start, or start a run later than yesterday; a routine is due a
#: grace ahead of ``every``: a quarter of ``every``, never under the floor nor over the cap.
MIN_DUE_GRACE = timedelta(minutes=5)
MAX_DUE_GRACE = timedelta(hours=6)
_ERROR_LIMIT = 200


def due_grace(every: timedelta) -> timedelta:
    """Return how far ahead of ``every`` a routine is due: a quarter of it, between five minutes and six hours."""
    return min(max(every / 4, MIN_DUE_GRACE), MAX_DUE_GRACE)


def library_version() -> str:
    """Return the installed bricksmith version, ``unknown`` when it cannot be read."""
    try:
        return importlib.metadata.version("bricksmith")
    except importlib.metadata.PackageNotFoundError:
        return "unknown"


def stamp(moment: datetime) -> str:
    """Return ``moment`` as a UTC ISO string with seconds, which sorts as time does."""
    return moment.astimezone(UTC).isoformat(timespec="seconds")


@dataclass(frozen=True)
class RunOutcome:
    """What one run produced: the result, the line appended and the alert deliveries."""

    result: RoutineResult
    entry: LedgerEntry
    deliveries: tuple[DeliveryRecord, ...] = ()

    @property
    def exit_ok(self) -> bool:
        """Whether the run counts as a pass: ``failed`` and ``unknown`` never do."""
        return self.result.state in SUCCESS_STATES

    def to_dict(self) -> dict[str, Any]:
        """Return the serializable form."""
        return {
            "deliveries": [d.to_dict() for d in self.deliveries],
            "entry": self.entry.to_dict(),
            "result": self.result.to_dict(),
        }


def _call(name: str, load: Callable[[], Routine], context: RoutineContext) -> tuple[RoutineResult, str]:
    try:
        result = load()(context)
        if not isinstance(result, RoutineResult):
            msg = f"routine returned {type(result).__name__}, not RoutineResult"
            raise TypeError(msg)  # noqa: TRY301 - the same path as a raised error
    except Exception as error:  # noqa: BLE001 - a routine is arbitrary code; its failure is a recorded result
        from bricksmith.ops.redact import redact_text  # noqa: PLC0415 - loaded where used

        error_class = type(error).__name__
        detail = f"{error_class}: {redact_text(str(error), (), _ERROR_LIMIT)}"
        finding = RoutineFinding(ERROR_CODE, "critical", name, detail)
        return RoutineResult(UNKNOWN, (finding,), (), f"the routine raised {error_class}"), error_class
    return result, ""


def _alerts(spec: RoutineSpec, result: RoutineResult) -> list[Any]:
    from bricksmith.ops.notify import AlertEvent  # noqa: PLC0415 - loaded where used

    floor = SEVERITIES.index(spec.severity)
    return [
        AlertEvent(
            "routine_finding",
            f"{spec.name}:{finding.subject}",
            f"{finding.code}: {finding.detail}",
            finding.severity,
            finding.code,
            target=spec.name,
            details={"routine": spec.name, "state": result.state},
        )
        for finding in result.findings
        if SEVERITIES.index(finding.severity) >= floor
    ]


def run_routine(  # noqa: PLR0913 - one keyword per collaborator the caller may replace
    spec: RoutineSpec,
    context: RoutineContext,
    store: LedgerStore,
    *,
    notifier: AlertNotifier | None = None,
    routine: Routine | None = None,
    version: str | None = None,
) -> RunOutcome:
    """Run ``spec``, append one ledger entry and alert on the findings at or above the routine's severity.

    Alerts need a ``notifier``. A raised exception never escapes, loading the routine included: it is recorded as
    ``unknown`` with its class.
    """
    started = context.clock()
    result, error = _call(spec.name, lambda: routine or load_routine(spec.implementation), context)
    entry = LedgerEntry(
        spec.name,
        stamp(started),
        stamp(context.clock()),
        result.state,
        tuple(sorted({f.code for f in result.findings})),
        version if version is not None else library_version(),
        error,
        result.summary,
    )
    store.append(entry)
    deliveries: list[DeliveryRecord] = []
    if notifier is not None and result.state != OK:
        for alert in _alerts(spec, result):
            deliveries.extend(notifier.notify(alert))
    return RunOutcome(result, entry, tuple(deliveries))


@dataclass(frozen=True)
class RoutineStatus:
    """Where one routine stands: its last run, its last success and whether it is overdue."""

    name: str
    every: str
    enabled: bool
    last_state: str
    last_run: str
    last_success: str
    due: str
    overdue: bool

    def to_dict(self) -> dict[str, Any]:
        """Return the serializable form."""
        return {
            "due": self.due,
            "enabled": self.enabled,
            "every": self.every,
            "last_run": self.last_run,
            "last_state": self.last_state,
            "last_success": self.last_success,
            "name": self.name,
            "overdue": self.overdue,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> RoutineStatus:
        """Rebuild a status from :meth:`to_dict`."""
        return cls(
            str(data["name"]), str(data["every"]), bool(data["enabled"]), str(data["last_state"]),
            str(data["last_run"]), str(data["last_success"]), str(data["due"]), bool(data["overdue"]),
        )  # fmt: skip


def routine_status(spec: RoutineSpec, store: LedgerStore, now: datetime) -> RoutineStatus:
    """Return the status of ``spec``, overdue when it never succeeded or its cadence has run out.

    The cadence is ``every`` less :func:`due_grace`, counted from when the last success started.
    """
    entries = store.entries(spec.name)
    successes = [e for e in entries if e.state in SUCCESS_STATES]
    last = entries[-1] if entries else None
    success = successes[-1].finished if successes else ""
    due = stamp(datetime.fromisoformat(successes[-1].started) + spec.every - due_grace(spec.every)) if successes else ""
    overdue = not success or stamp(now) >= due
    return RoutineStatus(
        spec.name, spec.every_text, spec.enabled, last.state if last else "never", last.finished if last else "",
        success, due, overdue,
    )  # fmt: skip
