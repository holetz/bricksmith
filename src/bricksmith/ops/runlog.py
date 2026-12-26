"""A durable run log: run events appended to a local JSON Lines store (optionally a Delta table), read back as runs.

:class:`RunLogSink` is an :class:`bricksmith.ops.events.EventSink`: pass it as ``events=`` to
:func:`bricksmith.runner.execute.run_plan` (or any executor that emits :class:`~bricksmith.ops.events.Event`) and each
event lands as one line, exactly :meth:`Event.to_json_line` (already redacted), in ``<project>/.bricksmith/runlog/
events.jsonl`` by default. With a :class:`DeltaEvents` mirror the same event is also inserted into a Delta table through
any statement runner (``run(statement, params)``), with named parameters only. The store is the event stream itself, so
any :class:`~bricksmith.ops.events.JsonLinesSink` output is readable too.

:func:`read_runs` rebuilds the runs: their state, start and end, and per task its first start (and the process that
made it), its end, attempts (one per
``task_started``, over every claim of the task; :attr:`TaskRecord.at_least` when the log may have lost one), final
state, the stints it had on each process (a second one when another worker took it over), classified error and the
descendants a failure blocked (transitively, from ``blocked_by``). A line that is not
an event is skipped and counted, never fatal.

A run whose process ended without its ``run_finished`` stays ``running`` in the log. ``run_started`` and
``task_started`` events carry the emitting ``process`` (:func:`process_identity`), and :func:`reap_runs` closes a
running record whose processes are known to have ended (or that its caller knows is dead) with one ``run_finished``
event of the state ``abandoned``. A later start of the same run returns it to ``running``.
"""

from __future__ import annotations

import json
import os
import re
import socket
import threading
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from bricksmith._jsonl import new_line
from bricksmith.errors import ConfigError
from bricksmith.ops.events import (
    LAUNCHER_CYCLE,
    RUN_FINISHED,
    RUN_STARTED,
    TASK_FINISHED,
    TASK_RETRY,
    TASK_STARTED,
    WORKER_STARTED,
    Event,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Iterable, Mapping

#: Where a project's run log lives, relative to the project directory.
DEFAULT_PATH = Path(".bricksmith") / "runlog" / "events.jsonl"
#: The columns of the Delta mirror, in insert order.
DELTA_COLUMNS = ("run_id", "time", "kind", "task_id", "state", "attempt", "seconds", "payload")
_IDENT = r"`?[A-Za-z_][A-Za-z0-9_]*`?"
_TABLE = re.compile(rf"^{_IDENT}\.{_IDENT}\.{_IDENT}$")
RUNNING = "running"
FAILED = "failed"
BLOCKED = "blocked"
#: The state of a run whose process ended without finishing it, as :func:`reap_runs` closes it.
ABANDONED = "abandoned"
#: The state of a stint whose worker was lost: the queue gave the task up, and when the worker stopped is not recorded.
GIVEN_UP = "given-up"
_TASK_KINDS = (TASK_STARTED, TASK_RETRY, TASK_FINISHED)


def process_identity() -> str:
    """Return this process as ``<host>-<pid>``; a queue worker id starts with the same prefix."""
    return f"{socket.gethostname()}-{os.getpid()}"


class StatementRunner(Protocol):
    """Anything that runs one statement with named parameters (the monitoring ``SqlRunner`` fits)."""

    def run(self, statement: str, params: Mapping[str, object] | None = None) -> object:
        """Execute ``statement`` with ``params``."""
        ...


class DeltaEvents:
    """Insert each event into the Delta table ``catalog.schema.table`` with named parameters (the caller owns it)."""

    def __init__(self, sql: StatementRunner, table: str) -> None:
        """Bind the runner and the table; a name that is not three plain identifiers is refused."""
        if not _TABLE.match(table.strip()):
            msg = f"run log table must be catalog.schema.table with plain identifiers, got {table!r}"
            raise ConfigError(msg)
        self.sql, self.table = sql, table.strip()
        marks = ", ".join(f":{c}" for c in DELTA_COLUMNS)
        self.statement = f"INSERT INTO {self.table} ({', '.join(DELTA_COLUMNS)}) VALUES ({marks})"  # noqa: S608

    def write(self, event: Event) -> None:
        """Insert one event."""
        data = event.to_dict()
        self.sql.run(self.statement, {
            "run_id": event.run_id, "time": event.time, "kind": event.kind, "task_id": event.task_id or None,
            "state": event.state or None, "attempt": event.attempt, "seconds": event.seconds,
            "payload": json.dumps(data, sort_keys=True, separators=(",", ":")),
        })  # fmt: skip


class RunLogSink:
    """Append every event to the local store, then to the Delta mirror when one is given; thread safe."""

    def __init__(self, path: Path | str = DEFAULT_PATH, *, delta: DeltaEvents | None = None) -> None:
        """Keep the store's path (its directory is created on the first event) and the optional mirror."""
        self.path, self.delta = Path(path), delta
        self._lock = threading.Lock()

    @classmethod
    def for_project(cls, project: Path | str, *, delta: DeltaEvents | None = None) -> RunLogSink:
        """Return the sink writing to the project's default store."""
        return cls(Path(project) / DEFAULT_PATH, delta=delta)

    def emit(self, event: Event) -> None:
        """Append one line (and mirror it); an error propagates to the caller, which never lets it fail a run."""
        line = event.to_json_line() + "\n"
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as stream:
                stream.write(new_line(self.path) + line)
            if self.delta is not None:
                self.delta.write(event)


@dataclass
class Stint:
    """The time one process held a task; ``finished`` and ``state`` are empty until the log says how it ended.

    They stay empty when another process took the task over, or the same one started it afresh with no end logged in
    between: when the first attempt stopped is not recorded.
    """

    process: str
    started: str
    finished: str = ""
    state: str = ""


@dataclass
class TaskRecord:
    """One task of a run as the log tells it."""

    task_id: str
    state: str = "pending"
    started: str = ""
    finished: str = ""
    attempts: int = 0
    seconds: float | None = None
    error: dict[str, str] | None = None
    blocked_by: tuple[str, ...] = ()
    targets: tuple[str, ...] = ()
    blocks: tuple[str, ...] = ()
    spark: dict[str, Any] | None = None
    process: str = ""
    stints: list[Stint] = field(default_factory=list)
    #: The ``task_started`` events of the task, and the highest attempt number one of its events carried.
    starts: int = 0
    numbered: int = 0
    #: Whether ``attempts`` is a floor: the log starts late, or some of it was lost or could not be read.
    at_least: bool = False

    def count(self, attempt: int) -> None:
        """Take an event's attempt number (a queue worker counts from one again on each claim)."""
        self.numbered = max(self.numbered, attempt)
        self.attempts = max(self.starts, self.numbered)

    def payload(self) -> dict[str, Any]:
        """Return the task as JSON-able fields; ``spark`` only when the run collected resource metrics."""
        data = {
            "task_id": self.task_id, "state": self.state, "started": self.started, "finished": self.finished,
            "attempts": self.attempts, "seconds": self.seconds, "error": self.error,
            "blocked_by": list(self.blocked_by), "targets": list(self.targets), "blocks": list(self.blocks),
        }  # fmt: skip
        if self.spark:
            data["spark"] = dict(self.spark)
        if self.at_least:
            data["attempts_at_least"] = True
        return data


@dataclass
class RunRecord:
    """One run as the log tells it: ``running`` until its ``run_finished`` arrives."""

    run_id: str
    #: The plan of the run's latest event that names one: every event does, and a queue worker logs no ``run_started``.
    plan_fingerprint: str = ""
    environment: str = ""
    state: str = RUNNING
    started: str = ""
    finished: str = ""
    planned_tasks: int | None = None
    tasks: dict[str, TaskRecord] = field(default_factory=dict)
    processes: list[str] = field(default_factory=list)
    #: The class each queue worker declared, by worker id (``worker_started`` events).
    workers: dict[str, str] = field(default_factory=dict)
    #: Whether the run's start is missing: its first event is none a run can open with, or its first launcher cycle is
    #: not the launcher's first.
    late: bool | None = None
    #: Whether a launcher cycle was read: only the first one tells whether the start is missing.
    cycled: bool = False
    #: Whether the log of the run may be missing lines (it starts late, or a line of the store could not be read).
    incomplete: bool = False
    #: Every plan fingerprint the run's events carry; more than one when workers ran it from different plans.
    fingerprints: list[str] = field(default_factory=list)

    def worker_classes(self, process: str) -> list[str]:
        """Return the classes recorded for ``process``: a worker's id is the process's or starts with it."""
        return sorted({c for w, c in self.workers.items() if w == process or w.startswith(f"{process}-")})

    @property
    def failures(self) -> list[TaskRecord]:
        """The tasks that failed, in the order they appear."""
        return [t for t in self.tasks.values() if t.state == FAILED]

    @property
    def blocked(self) -> list[TaskRecord]:
        """The tasks a failure blocked."""
        return [t for t in self.tasks.values() if t.state == BLOCKED]

    def counts(self) -> dict[str, int]:
        """Return how many tasks are in each state, with ``total`` (the planned count when the run announced it)."""
        counts: dict[str, int] = {}
        for task in self.tasks.values():
            counts[task.state] = counts.get(task.state, 0) + 1
        counts["total"] = max(self.planned_tasks or 0, len(self.tasks))
        return counts

    def payload(self) -> dict[str, Any]:
        """Return the run as JSON-able fields, tasks in log order."""
        return {
            "run_id": self.run_id, "plan_fingerprint": self.plan_fingerprint, "environment": self.environment,
            "state": self.state, "started": self.started, "finished": self.finished, "counts": self.counts(),
            "tasks": [t.payload() for t in self.tasks.values()],
        }  # fmt: skip


@dataclass
class RunLog:
    """The runs a store holds, most recent first, and how many lines were not events."""

    runs: list[RunRecord]
    skipped: int = 0

    def get(self, run_id: str) -> RunRecord | None:
        """Return the run ``run_id``, or ``None``."""
        return next((r for r in self.runs if r.run_id == run_id), None)


def _task(run: RunRecord, data: Mapping[str, Any]) -> TaskRecord:
    task_id = str(data["task_id"])
    if task_id not in run.tasks:
        run.tasks[task_id] = TaskRecord(task_id)
    return run.tasks[task_id]


def _hold(task: TaskRecord, process: str, time: str, *, afresh: bool) -> None:
    """Open a stint of ``process`` on the task; a retry on the same process goes on with the open one.

    ``afresh`` marks a first attempt: a queue worker counts from one again on each claim, so an open stint of its own is
    an attempt that ended (a timeout, say) with no line in the log.
    """
    last = task.stints[-1] if task.stints else None
    if process and (afresh or last is None or last.process != process or last.finished):
        task.stints.append(Stint(process, time))


def _end(task: TaskRecord, state: str, time: str, *, settled: bool) -> None:
    """Record how a task finished, and end its last stint.

    A task the queue ``settled`` ran no attempt then: one whose last stint ended keeps that end, and an open stint is a
    worker that was lost.
    """
    task.state = state
    last = task.stints[-1] if task.stints else None
    if settled and last is not None and last.finished:
        return
    task.finished = time
    if last is not None:
        last.finished, last.state = time, GIVEN_UP if settled else state


def _start(task: TaskRecord, data: Mapping[str, Any], fields: Mapping[str, Any], time: str) -> None:
    """Record one attempt of a task: its first start and process, the stint and the attempt's number."""
    if isinstance(fields.get("process"), str):
        task.process = task.process if task.started else fields["process"]
        first = data.get("kind") == TASK_STARTED and int(data.get("attempt") or 0) <= 1
        _hold(task, fields["process"], time, afresh=first)
    task.started = task.started or time
    task.state = RUNNING
    task.starts += data.get("kind") == TASK_STARTED
    task.count(int(data.get("attempt") or 0))


def _identify(run: RunRecord, data: Mapping[str, Any]) -> None:
    """Take the plan and the environment from any event of the run: each one carries both."""
    run.environment = str(data.get("environment") or run.environment)
    run.plan_fingerprint = str(data.get("plan_fingerprint") or run.plan_fingerprint)
    if run.plan_fingerprint and run.plan_fingerprint not in run.fingerprints:
        run.fingerprints.append(run.plan_fingerprint)


def _note_opening(run: RunRecord, data: Mapping[str, Any]) -> None:
    """Tell from the first event of a task, a worker or the run whether the log starts late.

    A complete log opens with ``run_started``, ``worker_started``, the first attempt of a task, or the end of a task
    that never started (an input guard, an import): a worker without a startup record logs nothing before those.

    A launcher numbers its cycles from 1, so a first ``launcher_cycle`` above 1 says that the start was lost, whatever
    came before it. A first cycle, one with no number (an older launcher's) or any other kind tells nothing, and the
    next event decides.
    """
    kind = data.get("kind")
    if kind == LAUNCHER_CYCLE and not run.cycled:
        run.cycled = True
        fields = data.get("fields")
        number = fields.get("cycle") if isinstance(fields, dict) else None
        if isinstance(number, int) and number > 1:
            run.late = True
    if run.late is not None or kind not in (RUN_STARTED, RUN_FINISHED, WORKER_STARTED, *_TASK_KINDS):
        return
    opens = kind in (RUN_STARTED, WORKER_STARTED)
    if kind == TASK_STARTED:
        opens = int(data.get("attempt") or 0) <= 1
    elif kind == TASK_FINISHED:
        # a task a failure blocked is logged only when its run ends, after the run's first line
        never_started = not data.get("attempt") and not (data.get("fields") or {}).get("blocked_by")
        opens = never_started and data.get("state") in (FAILED, BLOCKED)
    run.late = not opens


def _apply(run: RunRecord, data: Mapping[str, Any]) -> None:
    kind, time = data.get("kind"), str(data.get("time") or "")
    fields = data.get("fields") or {}
    _identify(run, data)
    if kind in (RUN_STARTED, TASK_STARTED, TASK_RETRY):
        process = fields.get("process")
        if isinstance(process, str) and process and process not in run.processes:
            run.processes.append(process)
        if run.state == ABANDONED:
            run.state, run.finished = RUNNING, ""
    if kind == RUN_STARTED:
        run.started = run.started or time
        tasks = fields.get("tasks")
        run.planned_tasks = tasks if isinstance(tasks, int) else run.planned_tasks
    elif kind == RUN_FINISHED:
        run.finished, run.state = time, str(data.get("state") or "finished")
    elif kind == WORKER_STARTED and fields.get("worker_id") and fields.get("worker_class"):
        run.workers[str(fields["worker_id"])] = str(fields["worker_class"])
    elif kind in (TASK_STARTED, TASK_RETRY) and data.get("task_id"):
        _start(_task(run, data), data, fields, time)
    elif kind == TASK_FINISHED and data.get("task_id"):
        task = _task(run, data)
        _end(task, str(data.get("state") or "finished"), time, settled=bool(fields.get("settled_by")))
        task.count(int(data.get("attempt") or 0))
        task.seconds = data.get("seconds")
        task.error = dict(data["error"]) if data.get("error") else None
        task.blocked_by = tuple(fields.get("blocked_by") or ())
        task.targets = tuple(data.get("targets") or ())
        spark = fields.get("spark")
        task.spark = dict(spark) if isinstance(spark, dict) else task.spark
    run.started = run.started or time


def _close_blocks(run: RunRecord) -> None:
    """Give every failed or blocked task the descendants it blocked, transitively."""
    direct: dict[str, set[str]] = {}
    for task in run.tasks.values():
        for upstream in task.blocked_by:
            direct.setdefault(upstream, set()).add(task.task_id)
    for task in run.tasks.values():
        seen: set[str] = set()
        todo = list(direct.get(task.task_id, ()))
        while todo:
            down = todo.pop()
            if down not in seen:
                seen.add(down)
                todo.extend(direct.get(down, ()))
        task.blocks = tuple(sorted(seen))


def parse_runs(lines: Iterable[str], limit: int | None = None) -> RunLog:
    """Rebuild runs from event lines; keep the ``limit`` most recent (by start) when given."""
    runs: dict[str, RunRecord] = {}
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
        run_id = str(data["run_id"])
        run = runs.setdefault(run_id, RunRecord(run_id))
        _note_opening(run, data)
        _apply(run, data)
    ordered = sorted(runs.values(), key=lambda r: r.started, reverse=True)
    for run in ordered:
        _close_blocks(run)
        run.incomplete = bool(run.late or skipped)
        for task in run.tasks.values():
            task.at_least = run.incomplete or task.numbered > task.starts
    return RunLog(ordered if limit is None else ordered[:limit], skipped)


@dataclass(frozen=True)
class ReapedRun:
    """A running record :func:`reap_runs` closes (or would close) as abandoned, and why."""

    run_id: str
    reason: str

    def to_dict(self) -> dict[str, str]:
        """Return the JSON form."""
        return {"run_id": self.run_id, "reason": self.reason}


def _dead(run: RunRecord, alive: Callable[[str], bool | None], dead_runs: Collection[str]) -> str | None:
    """Return why ``run`` is dead, or ``None`` while one of its processes may still be running it."""
    states = [alive(p) for p in run.processes]
    if states and all(state is False for state in states):
        return "its process ended: " + ", ".join(run.processes)
    if run.run_id in dead_runs and not any(state is True for state in states):
        return "no live claim holds its queue"
    return None


def reap_runs(  # noqa: PLR0913 - the store, the liveness inputs and the write switch
    path: Path | str,
    *,
    alive: Callable[[str], bool | None],
    dead_runs: Collection[str] = (),
    apply: bool = False,
    clock: Callable[[], datetime] | None = None,
    log: RunLog | None = None,
) -> list[ReapedRun]:
    """Return the ``running`` records of the store at ``path`` whose process ended; close them with ``apply``.

    A record is dead when every process it recorded is known ended (``alive(process)`` is ``False``; ``None`` means
    unknown, as for another host), or when its run id is in ``dead_runs`` and none of its processes is known alive.
    With ``apply`` one ``run_finished`` event of the state ``abandoned`` and ``fields.reaped`` (the reason) is appended
    per dead record. ``log`` is the store already read, when the caller has it.
    """
    runs = log if log is not None else read_runs(path)
    reaped = [
        ReapedRun(run.run_id, reason)
        for run in runs.runs
        if run.state == RUNNING and (reason := _dead(run, alive, dead_runs)) is not None
    ]
    if apply and reaped:
        sink = RunLogSink(path)
        now = (clock or (lambda: datetime.now(UTC)))().isoformat(timespec="milliseconds")
        for item in reaped:
            run = runs.get(item.run_id) or RunRecord(item.run_id)
            sink.emit(Event(
                RUN_FINISHED, item.run_id, run.plan_fingerprint, environment=run.environment, time=now,
                state=ABANDONED, fields={"reaped": item.reason},
            ))  # fmt: skip
    return reaped


def read_runs(path: Path | str, limit: int | None = None) -> RunLog:
    """Read the store at ``path`` (missing → no runs) and rebuild its runs.

    Any other :class:`OSError` is raised: a store that is there and cannot be opened is not one with no runs.
    """
    try:
        with Path(path).open(encoding="utf-8") as stream:
            return parse_runs(stream, limit)
    except FileNotFoundError:
        return RunLog([])


__all__ = [
    "ABANDONED", "DEFAULT_PATH", "DELTA_COLUMNS", "GIVEN_UP", "DeltaEvents", "ReapedRun", "RunLog", "RunLogSink",
    "RunRecord", "StatementRunner", "Stint", "TaskRecord", "parse_runs", "process_identity", "read_runs", "reap_runs",
]  # fmt: skip
