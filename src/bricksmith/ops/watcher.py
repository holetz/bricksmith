"""A readiness watcher: persists readiness per period, notifies once per transition, never starts a run by default.

One call of :func:`watch_once` evaluates the declared inputs of one :class:`WatchScope`, derives its state (``ready``,
``waiting`` or ``unavailable``) and appends a :class:`Transition` to a :class:`ReadinessStateStore` only when the state
differs from the last recorded one. A transition is notified once through the
:class:`~bricksmith.ops.notify.AlertNotifier` and, in ``start`` mode only, hands the command that opens the run to a
:class:`RunStarter`. Two evaluations with the same state therefore record and notify nothing the second time.
In the default ``notify`` mode nothing is started: the notice and the result carry the command a person runs.

The period is an opaque label. Which tables are inputs, and what makes them ready, is the project's business
(``[[ops.inputs]]`` of ``bricksmith.toml``); a scheduler of the project's choice runs one call per tick.
"""

from __future__ import annotations

import json
import time
import tomllib
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from bricksmith.ops.errors import OpsConfigError
from bricksmith.ops.notify import AlertEvent
from bricksmith.ops.readiness import INCOMPLETE, MISSING, READY, STALE, UNAVAILABLE, evaluate_readiness

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from bricksmith.ops.notify import AlertNotifier, DeliveryRecord
    from bricksmith.ops.readiness import InputSpec, ReadinessReport, TableInspector

WAITING = "waiting"
STATES = (READY, WAITING, UNAVAILABLE)
NOTIFY = "notify"
START = "start"
MODES = (NOTIFY, START)
PROJECT_FILE = "bricksmith.toml"
DEFAULT_COMMAND = "bricksmith run apply --period {period}"
_KEYS = ("mode", "command")
_WAITING_STATUSES = (MISSING, STALE, INCOMPLETE)


class WatchError(OpsConfigError):
    """The watcher was asked for something it refuses; nothing was recorded."""

    code = "watch_refused"


@dataclass(frozen=True)
class WatchScope:
    """One thing the watcher follows: a period and an optional slice (an empty slice is the whole period)."""

    period: str
    slice: str = ""

    def __post_init__(self) -> None:
        """Refuse a blank period."""
        if not self.period.strip():
            msg = "a watch scope needs a non-blank period"
            raise WatchError(msg)

    @property
    def label(self) -> str:
        """Return ``period`` or ``period/slice``."""
        return f"{self.period}/{self.slice}" if self.slice else self.period


@dataclass(frozen=True)
class Transition:
    """One row of the state table: the scope entered ``state`` at ``at``, with the findings as ``evidence``."""

    period: str
    slice: str
    state: str
    previous: str
    at: float
    evidence: str
    transition_id: str

    def to_dict(self) -> dict[str, object]:
        """Return the stored form."""
        return {
            "period": self.period, "slice": self.slice, "state": self.state, "previous": self.previous,
            "at": self.at, "evidence": self.evidence, "transition_id": self.transition_id,
        }  # fmt: skip

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Transition:
        """Build a transition from its stored form."""
        return cls(
            str(data["period"]), str(data.get("slice") or ""), str(data["state"]), str(data.get("previous") or ""),
            float(data["at"]), str(data.get("evidence") or ""), str(data["transition_id"]),
        )  # fmt: skip

    def line(self) -> str:
        """Return the one-line text form."""
        when = datetime.fromtimestamp(self.at, tz=UTC).isoformat(timespec="seconds")
        scope = f"{self.period}/{self.slice}" if self.slice else self.period
        return f"{when}  {scope}  {self.previous or '-'} -> {self.state}"


class ReadinessStateStore(Protocol):
    """Where transitions are kept. It appends and reads; it never changes or removes a row."""

    def ensure(self) -> None:
        """Make the store ready to append to."""
        ...

    def last(self, scope: WatchScope) -> Transition | None:
        """Return the scope's newest transition, or ``None`` when it was never observed."""
        ...

    def append(self, transition: Transition) -> None:
        """Append ``transition``."""
        ...

    def history(self, period: str, slice_: str | None = None) -> list[Transition]:
        """Return a period's transitions oldest first; ``slice_`` narrows to one slice."""
        ...


class MemoryStateStore:
    """The transitions in process (tests and single-run use)."""

    def __init__(self) -> None:
        """Start empty."""
        self._rows: tuple[Transition, ...] = ()

    def ensure(self) -> None:
        """Nothing to prepare in process."""

    def last(self, scope: WatchScope) -> Transition | None:
        """Return the scope's newest transition."""
        rows = self.history(scope.period, scope.slice)
        return rows[-1] if rows else None

    def append(self, transition: Transition) -> None:
        """Append ``transition``."""
        self._rows = (*self._rows, transition)

    def history(self, period: str, slice_: str | None = None) -> list[Transition]:
        """Return the period's transitions oldest first."""
        found = [t for t in self._rows if t.period == period and (slice_ is None or t.slice == slice_)]
        return sorted(found, key=lambda t: (t.at, t.transition_id))


class RunStarter(Protocol):
    """Opens a run; only ever called in ``start`` mode, once per transition to ``ready``."""

    def start(self, command: str, scope: WatchScope) -> None:
        """Run ``command`` for ``scope``; raise to signal a failed start."""
        ...


@dataclass(frozen=True)
class WatcherConfig:
    """The ``[ops.watcher]`` table: the start mode (``notify`` by default) and the command that opens the run."""

    mode: str = NOTIFY
    command: str = DEFAULT_COMMAND

    def __post_init__(self) -> None:
        """Refuse an unknown mode or a blank command."""
        if self.mode not in MODES:
            msg = f"{PROJECT_FILE}: ops.watcher.mode must be {' or '.join(MODES)}, got {self.mode!r}"
            raise OpsConfigError(msg)
        if not self.command.strip():
            msg = f"{PROJECT_FILE}: ops.watcher.command must not be blank"
            raise OpsConfigError(msg)

    def command_for(self, scope: WatchScope) -> str:
        """Return the command with ``{period}`` and ``{slice}`` filled in; a slice the template omits is appended."""
        text = self.command.replace("{period}", scope.period).replace("{slice}", scope.slice)
        if scope.slice and "{slice}" not in self.command:
            text += f" --slice {scope.slice}"
        return text


def parse_watcher_config(data: Mapping[str, Any]) -> WatcherConfig:
    """Validate the ``[ops.watcher]`` table of a parsed project file."""
    ops = data.get("ops", {})
    raw = ops.get("watcher", {}) if isinstance(ops, dict) else {}
    unknown = sorted(set(raw) - set(_KEYS)) if isinstance(raw, dict) else []
    if not isinstance(raw, dict) or unknown:
        msg = f"{PROJECT_FILE}: [ops.watcher] accepts only {list(_KEYS)}" + (f"; got {unknown}" if unknown else "")
        raise OpsConfigError(msg)
    return WatcherConfig(str(raw.get("mode", NOTIFY)), str(raw.get("command", DEFAULT_COMMAND)))


def load_watcher_config(root: Path | str = ".") -> WatcherConfig:
    """Read ``[ops.watcher]`` under ``root``; a missing file or table means ``notify`` mode."""
    path = Path(root) / PROJECT_FILE
    if not path.is_file():
        return WatcherConfig()
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as error:
        msg = f"{PROJECT_FILE} is not valid TOML: {error}"
        raise OpsConfigError(msg) from None
    return parse_watcher_config(data)


def state_of(report: ReadinessReport) -> str:
    """Return ``ready``; ``waiting`` when an input is missing, stale or incomplete; else ``unavailable``."""
    if report.ready:
        return READY
    if any(f.status in _WAITING_STATUSES for f in report.findings):
        return WAITING
    return UNAVAILABLE


@dataclass(frozen=True)
class WatchResult:
    """What one evaluation did: the state, whether it was a transition, the notices and the command to open the run."""

    scope: WatchScope
    state: str
    previous: str
    transition: Transition | None
    command: str
    notices: tuple[DeliveryRecord, ...] = ()
    started: bool = False
    start_error: str = ""
    report: ReadinessReport | None = field(default=None, repr=False)

    def to_dict(self) -> dict[str, object]:
        """Return the serializable form."""
        return {
            "period": self.scope.period, "slice": self.scope.slice, "state": self.state, "previous": self.previous,
            "transition": None if self.transition is None else self.transition.to_dict(),
            "command": self.command, "started": self.started, "start_error": self.start_error,
            "notices": [n.to_dict() for n in self.notices],
            "findings": [] if self.report is None else self.report.to_dict()["findings"],
        }  # fmt: skip

    def lines(self) -> list[str]:
        """Return the text form."""
        head = f"{self.scope.label}: {self.state}"
        if self.transition is None:
            return [f"{head} (unchanged since the last evaluation; nothing recorded)"]
        out = [f"{head} (was {self.previous or 'unobserved'}; transition recorded)"]
        if self.state == READY:
            out.append(("started: " if self.started else "to open the run: ") + self.command)
        if self.start_error:
            out.append(f"start failed: {self.start_error}")
        return out


def _alert(scope: WatchScope, transition: Transition, command: str) -> AlertEvent:
    regressed = transition.previous == READY or transition.state == UNAVAILABLE
    message = f"inputs of {scope.label} are {transition.state}"
    if transition.state == READY:
        message += f"; to open the run: {command}"
    return AlertEvent(
        kind="readiness_transition",
        subject=scope.label,
        message=message,
        severity="warning" if regressed else "info",
        error_class="",
        target=scope.label,
        occurred_at=datetime.fromtimestamp(transition.at, UTC).isoformat(timespec="seconds"),
        key=f"readiness:{scope.label}:{transition.transition_id}",
        details={"state": transition.state, "previous": transition.previous, "command": command},
    )


def watch_once(  # noqa: PLR0913 - the scope, the inputs and the injected collaborators
    scope: WatchScope,
    inputs: Sequence[InputSpec],
    inspector: TableInspector,
    store: ReadinessStateStore,
    *,
    config: WatcherConfig | None = None,
    notifier: AlertNotifier | None = None,
    starter: RunStarter | None = None,
    now: float | None = None,
) -> WatchResult:
    """Evaluate ``scope`` once; record, notify and (in ``start`` mode) start only on a transition.

    The effects run in a fixed order: append the transition, notify, start. A crash after the append loses at most a
    notice, never repeats one. ``notify`` mode never calls ``starter``; ``start`` mode without a starter is refused.
    """
    settings = config or WatcherConfig()
    if settings.mode == START and starter is None:
        msg = "start mode needs a starter; a watcher that cannot start a run must not claim to"
        raise WatchError(msg)
    specs = [s.for_scope(scope.period, scope.slice) for s in inputs if s.slice in ("", scope.slice)]
    if not specs:
        msg = f"no input is declared for scope {scope.label}; declare [[ops.inputs]] in {PROJECT_FILE}"
        raise WatchError(msg)
    store.ensure()
    at = time.time() if now is None else now
    report = evaluate_readiness(specs, inspector, datetime.fromtimestamp(at, UTC))
    state = state_of(report)
    last = store.last(scope)
    previous = "" if last is None else last.state
    command = settings.command_for(scope)
    if last is not None and last.state == state:
        return WatchResult(scope, state, previous, None, command, report=report)
    evidence = json.dumps(report.to_dict()["findings"], sort_keys=True)
    transition = Transition(scope.period, scope.slice, state, previous, at, evidence, uuid.uuid4().hex)
    store.append(transition)
    notices: tuple[DeliveryRecord, ...] = ()
    if notifier is not None and (last is not None or state != WAITING):
        notices = notifier.notify(_alert(scope, transition, command))
    started, problem = False, ""
    if settings.mode == START and state == READY and starter is not None:
        try:
            starter.start(command, scope)
            started = True
        except Exception as error:  # noqa: BLE001 - the starter is platform code; the failure is reported, never retried
            problem = f"{type(error).__name__}: {error}"
    return WatchResult(scope, state, previous, transition, command, notices, started, problem, report)


__all__ = [
    "DEFAULT_COMMAND", "MODES", "NOTIFY", "START", "STATES", "WAITING", "MemoryStateStore", "ReadinessStateStore",
    "RunStarter", "Transition", "WatchError", "WatchResult", "WatchScope", "WatcherConfig", "load_watcher_config",
    "parse_watcher_config", "state_of", "watch_once",
]  # fmt: skip
