"""The plan a run of the run log had: its saved record, else rebuilt, and trusted only on an equal fingerprint.

The run log holds a run's plan fingerprint and not its plan, so it does not say which task waited for which.
:class:`Plans` first reads the plan the run opened with from its saved record
(``<project>/.bricksmith/fingerprints/<run_id>.json``, :mod:`bricksmith.runner.fingerprint`), which holds a selection or
a period as it ran. Without one it rebuilds the project's plan offline (static discovery, no workspace): the plan of
every task for no target, the process's own target and each declared target, on the day the run started. Either plan
gives its edges only when it has the run's fingerprint, which covers every task, edge and target. When neither does, the
answer says what was wrong with the record and with the rebuild.

Building the graph costs time, so :meth:`Plans.peek` never builds: it returns what :meth:`Plans.look` found before. A
match is kept for good, the fingerprint proves it. Any other answer is kept until a person asks to read again
(:meth:`Plans.asked`).
"""

from __future__ import annotations

import json
import logging
import threading
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime
from typing import TYPE_CHECKING

from bricksmith.errors import PlanError, UsageError, ValidationError
from bricksmith.failures import trail
from bricksmith.portal.reasons import short_reason

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping
    from pathlib import Path

    from bricksmith.ops.runlog import RunRecord
    from bricksmith.plan.model import Plan, PlanEntry

LOG = logging.getLogger("bricksmith.portal")
#: The answers of a look: the run's own plan, none like it, a plan that could not be built, no fingerprint in the log,
#: more than one there.
MATCHED, DIFFERS, UNREAD, UNRECORDED, MIXED = "matched", "differs", "unread", "unrecorded", "mixed"
#: The state before anyone looked.
UNLOOKED = "unlooked"

_DIFFERS = (
    "no plan of this project has this run's fingerprint: the tasks changed since, or it ran a selection or a period"
)
#: What is wrong with a saved record, as the reason says it.
NOT_SAVED = "no plan was saved for this run"
UNREADABLE_RECORD = "the saved plan of this run could not be read"
OTHER_VERSION = "the saved plan of this run is of another version"
OTHER_PLAN = "the saved plan of this run is not the plan the run log names"
_UNRECORDED = "the run log holds no plan fingerprint for this run"
_MIXED = "the run log holds more than one plan fingerprint for this run"


class _NoTasksError(PlanError):
    """The project holds no task: the one failure whose text is this module's own."""


@dataclass(frozen=True)
class RunPlan:
    """What is known of a run's plan: the state, why it is not known, and per task what it waits for."""

    state: str
    reason: str = ""
    #: The tasks each planned task waits for, in plan order; a task the plan skips waits for nothing.
    edges: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    #: The tasks the plan lists and does not run.
    skips: frozenset[str] = frozenset()
    #: Each planned task's ``weight`` and ``worker_class``; ``None`` where the declared one is not valid.
    sizes: Mapping[str, Mapping[str, int | str | None]] = field(default_factory=dict)

    @property
    def known(self) -> bool:
        """Whether this is the plan the run had."""
        return self.state == MATCHED

    def payload(self) -> dict[str, str]:
        """Return the state and the reason."""
        return {"state": self.state, "reason": self.reason}


def _days(started: str) -> tuple[date, ...]:
    """Return the calendar days a run may have planned its periods from: this machine's, then UTC's."""
    try:
        moment = datetime.fromisoformat(started)
    except ValueError:
        return (datetime.now(UTC).date(),)
    moment = moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)
    return tuple(dict.fromkeys((moment.astimezone().date(), moment.astimezone(UTC).date())))


def _size(entry: PlanEntry) -> dict[str, int | str | None]:
    from bricksmith.runner.schedule import weight_of  # noqa: PLC0415 - the runner loads only for a look
    from bricksmith.runner.simulate import worker_class  # noqa: PLC0415

    found: dict[str, int | str | None] = {"weight": None, "worker_class": None}
    for name, read in (("weight", weight_of), ("worker_class", worker_class)):
        try:
            found[name] = read(entry)
        except ValidationError as error:
            LOG.warning("the %s of a planned task is not valid: %s", name, trail(error))
    return found


def _from_plan(plan: Plan) -> RunPlan:
    runs = {e.task_id for e in plan.to_run}
    edges = {e.task_id: tuple(e.depends_on) if e.task_id in runs else () for e in plan.entries}
    return RunPlan(MATCHED, "", edges, frozenset(edges) - runs, {e.task_id: _size(e) for e in plan.entries})


def _candidates(project: Path, record: RunRecord, problems: list[str]) -> Iterator[Plan]:
    """Yield the plans of the whole project the run may have had; a target that cannot be planned joins ``problems``."""
    from bricksmith.context import resolve_context  # noqa: PLC0415 - the graph loads only for a look
    from bricksmith.graph.build import build_graph  # noqa: PLC0415
    from bricksmith.plan.build import build_plan  # noqa: PLC0415
    from bricksmith.tasks.discovery import discover  # noqa: PLC0415
    from bricksmith.tasks.project import load_project  # noqa: PLC0415

    settings = load_project(project)
    discovery = discover(settings)
    if not discovery.definitions:
        msg = "no task was found in this project"
        raise _NoTasksError(msg)
    base = resolve_context(environment=record.environment or None)
    for target in dict.fromkeys((base.bundle_target, None, *settings.targets)):
        try:
            graph = build_graph(discovery, settings, context=replace(base, bundle_target=target), target=target or "")
            for today in _days(record.started):
                plan = build_plan(graph, today=today)
                if plan.errors:
                    problems.append(plan.errors[0].code)
                    break
                yield plan
        except Exception as error:  # noqa: BLE001 - one target that cannot be planned hides no other
            LOG.warning("the plan of target %s could not be built: %s", target or "(none)", trail(error))
            problems.append(short_reason(error, "runs"))


def _saved(project: Path, record: RunRecord) -> RunPlan | str:
    """Return the run's plan from its saved record, or what is wrong with the record."""
    from bricksmith.plan.model import PLAN_VERSION  # noqa: PLC0415
    from bricksmith.runner.fingerprint import (  # noqa: PLC0415 - the runner loads only for a look
        DEFAULT_DIR,
        RECORD_VERSION,
        FileFingerprintStore,
    )

    store = FileFingerprintStore(project / DEFAULT_DIR)
    try:
        path = store.path(record.run_id)
    except UsageError:  # a run id that cannot name a file: nothing was saved under it, and no file is looked for
        return NOT_SAVED
    try:
        found = store.load(record.run_id)
    except Exception as error:  # noqa: BLE001 - whatever is in the file, the run is only left without this source
        # the kind of the error only: its text can quote a value of the record, or a path
        LOG.warning("the saved plan of run %s could not be read: %s", record.run_id, type(error).__name__)
        return _wrong_record(path, (RECORD_VERSION, PLAN_VERSION))
    if found is None:
        return NOT_SAVED
    if found.run_id != record.run_id or found.plan.fingerprint != record.plan_fingerprint:
        return OTHER_PLAN
    return _from_plan(found.plan)


def _wrong_record(path: Path, versions: tuple[int, int]) -> str:
    """Tell what is wrong with a record that did not load: a file nobody can open, another version's, or no record."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        other = data["version"] != versions[0] or data["plan"]["version"] != versions[1]
    except FileNotFoundError:  # removed since the first read
        return NOT_SAVED
    except OSError as error:  # its text holds the path
        return f"{UNREADABLE_RECORD} ({type(error).__name__})"
    except Exception:  # noqa: BLE001 - not a record at all
        return UNREADABLE_RECORD
    return OTHER_VERSION if other else UNREADABLE_RECORD


def _look(project: Path, record: RunRecord) -> RunPlan:
    saved = _saved(project, record)
    if isinstance(saved, RunPlan):
        return saved
    built = _rebuilt(project, record)
    return built if built.known else replace(built, reason=f"{saved}, and {built.reason}")


def _rebuilt(project: Path, record: RunRecord) -> RunPlan:
    problems: list[str] = []
    built = False
    try:
        for plan in _candidates(project, record, problems):
            built = True
            if plan.fingerprint == record.plan_fingerprint:
                return _from_plan(plan)
    except Exception as error:  # noqa: BLE001 - a project that cannot be read leaves the run without its plan
        LOG.warning("the local plan could not be built: %s", trail(error))
        problems.append(str(error) if isinstance(error, _NoTasksError) else short_reason(error, "runs"))
    if problems:
        said = "the local plan could not be built"
        if built:
            said = "not every local plan could be built, and the others are not this run's"
        return RunPlan(UNREAD, f"{said}: {problems[0]}")
    return RunPlan(DIFFERS, _DIFFERS)


def _key(project: Path, record: RunRecord) -> tuple[Path, str, str, str]:
    """Return what an answer that is not a match is kept by: the record and the day are the run's own."""
    return project, record.plan_fingerprint, record.run_id, record.started


class Plans:
    """The plans looked up so far, by the run's fingerprint and, without a match, the run; thread safe."""

    def __init__(self) -> None:
        """Start with nothing looked up."""
        self._matched: dict[tuple[Path, str], RunPlan] = {}
        self._others: dict[tuple[Path, str, str, str], RunPlan] = {}
        self._press = ""
        self._lock = threading.Lock()
        self._building = threading.Lock()

    def asked(self, press: str) -> None:
        """Forget every answer but the matches when ``press`` (one "Read again" of a person) is a new one."""
        with self._lock:
            if press and press != self._press:
                self._press = press
                self._others.clear()

    def peek(self, project: Path, record: RunRecord) -> RunPlan:
        """Return what is known of the run's plan without building anything."""
        mark = record.plan_fingerprint
        if not mark:
            return RunPlan(UNRECORDED, _UNRECORDED)
        if len(record.fingerprints) > 1:
            return RunPlan(MIXED, _MIXED)
        with self._lock:
            found = self._matched.get((project, mark)) or self._others.get(
                (project, mark, record.run_id, record.started)
            )
        return found or RunPlan(UNLOOKED)

    def look(self, project: Path, record: RunRecord) -> RunPlan:
        """Return the run's plan, built once: a second caller waits for the first and takes its answer."""
        with self._building:
            found = self.peek(project, record)
            if found.state != UNLOOKED:
                return found
            found = _look(project, record)
            mark = record.plan_fingerprint
            with self._lock:
                if found.known:
                    self._matched[project, mark] = found
                else:
                    self._others[_key(project, record)] = found
            return found


__all__ = ["DIFFERS", "MATCHED", "MIXED", "UNLOOKED", "UNREAD", "UNRECORDED", "Plans", "RunPlan"]
