"""Input fingerprints: what a run's external inputs looked like when it opened, kept to list the minimal rerun later.

The *external inputs* of a plan are the tables its ``run`` entries read that no ``run`` entry of it writes
(:func:`external_inputs`). :func:`take_fingerprints` asks a :class:`FingerprintSource` for one
:class:`InputFingerprint` per such table: the newest data version (a Delta commit), optionally the row count of each
partition value, and a state (``ok``, ``missing`` or ``unreadable``). A source that raises is recorded as
``unreadable``, never propagated, so taking fingerprints can never keep a queue from opening.

A :class:`FingerprintRecord` holds the run id, the time, the plan the run opened with and its fingerprints; a
:class:`FingerprintStore` keeps it (:class:`FileFingerprintStore` as ``<run id>.json``, :class:`MemoryFingerprintStore`
in process). :class:`FingerprintRecorder` pairs a source with a store and is what
:func:`bricksmith.runner.queue.freeze_plan` takes when a new queue opens.

Standard library plus the plan model only; the Spark source lives in :mod:`bricksmith.runner.fingerprint_spark`.
"""

from __future__ import annotations

import glob
import json
import re
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from bricksmith.errors import PlanError, UsageError
from bricksmith.plan.build import build_batch_plan, build_plan
from bricksmith.plan.model import Plan

if TYPE_CHECKING:
    from collections.abc import Collection, Iterable, Mapping

    from bricksmith.graph.model import TaskGraph
    from bricksmith.plan.model import PlanEntry

#: The input was read and its version is recorded.
OK = "ok"
#: The input table did not exist.
MISSING = "missing"
#: The source failed on the input; it is always counted as rewritten.
UNREADABLE = "unreadable"
#: The most distinct partition values whose counts are recorded; a table with more records none.
MAX_PARTITIONS = 400
RECORD_VERSION = 1
_ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_RUN_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._=-]*$")
#: Where a project keeps its records.
DEFAULT_DIR = Path(".bricksmith") / "fingerprints"


@dataclass(frozen=True)
class InputFingerprint:
    """One input table: its ``version``, the row count of each ``partitions`` value (when cheap) and its state."""

    physical: str
    version: str = ""
    partitions: Mapping[str, int] = field(default_factory=dict)
    state: str = OK

    def to_dict(self) -> dict[str, object]:
        """Return the serializable form."""
        return {
            "partitions": dict(self.partitions), "physical": self.physical, "state": self.state,
            "version": self.version,
        }  # fmt: skip

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> InputFingerprint:
        """Rebuild a fingerprint from :meth:`to_dict` output."""
        partitions = {str(k): int(v) for k, v in dict(data.get("partitions") or {}).items()}
        return cls(str(data["physical"]), str(data.get("version", "")), partitions, str(data.get("state", OK)))


class FingerprintSource(Protocol):
    """Reads the current fingerprint of one table; it never writes."""

    def fingerprint(self, physical: str) -> InputFingerprint:
        """Return the fingerprint of ``physical`` (``missing`` when it does not exist)."""
        ...


@dataclass(frozen=True)
class FingerprintRecord:
    """What a run's inputs looked like when it opened, with the plan it opened with."""

    run_id: str
    taken: str
    plan: Plan
    inputs: Mapping[str, InputFingerprint]

    def to_dict(self) -> dict[str, object]:
        """Return the serializable form."""
        return {
            "inputs": {name: item.to_dict() for name, item in sorted(self.inputs.items())},
            "plan": self.plan.to_dict(), "run_id": self.run_id, "taken": self.taken, "version": RECORD_VERSION,
        }  # fmt: skip

    def to_json(self) -> str:
        """Return the record as stable JSON."""
        return json.dumps(self.to_dict(), indent=2, sort_keys=True) + "\n"

    @classmethod
    def from_json(cls, text: str) -> FingerprintRecord:
        """Read a record written by :meth:`to_json`; anything else is refused."""
        try:
            data = json.loads(text)
        except ValueError as error:
            msg = f"not a fingerprint record: {error}"
            raise UsageError(msg) from error
        if not isinstance(data, dict) or data.get("version") != RECORD_VERSION or "plan" not in data:
            msg = "not a fingerprint record: it is not one this version wrote"
            raise UsageError(msg)
        inputs = {name: InputFingerprint.from_dict(item) for name, item in dict(data["inputs"]).items()}
        return cls(str(data["run_id"]), str(data["taken"]), Plan.from_dict(data["plan"]), inputs)


class FingerprintStore(Protocol):
    """Keeps one :class:`FingerprintRecord` per run id."""

    def save(self, record: FingerprintRecord) -> None:
        """Write ``record``, replacing the run's earlier one."""
        ...

    def load(self, run_id: str) -> FingerprintRecord | None:
        """Return the run's record, or ``None`` when none was taken."""
        ...


class MemoryFingerprintStore:
    """Records kept in process."""

    def __init__(self) -> None:
        """Start empty."""
        self._records: dict[str, FingerprintRecord] = {}

    def save(self, record: FingerprintRecord) -> None:
        """Keep ``record``."""
        self._records[record.run_id] = record

    def load(self, run_id: str) -> FingerprintRecord | None:
        """Return the run's record, or ``None``."""
        return self._records.get(run_id)


class FileFingerprintStore:
    """Records kept as ``<directory>/<run id>.json``."""

    def __init__(self, directory: Path | str) -> None:
        """Keep records under ``directory`` (created on the first save)."""
        self.directory = Path(directory)

    def path(self, run_id: str) -> Path:
        """Return the file of the run's record; a run id that cannot name one is refused."""
        if not _RUN_ID.fullmatch(run_id) or ".." in run_id:
            msg = f"run id {run_id!r} cannot name a fingerprint file: use letters, digits and . _ = -"
            raise UsageError(msg)
        return self.directory / f"{run_id}.json"

    def save(self, record: FingerprintRecord) -> None:
        """Write the record, replacing the run's earlier one."""
        path = self.path(record.run_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(record.to_json(), encoding="utf-8")

    def load(self, run_id: str) -> FingerprintRecord | None:
        """Return the run's record, or ``None`` when the file is absent; one that cannot be opened raises."""
        try:
            text = self.path(run_id).read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        return FingerprintRecord.from_json(text)


def external_inputs(plan: Plan) -> tuple[str, ...]:
    """Return the tables the plan's run entries read that no run entry writes, sorted.

    A table a skipped entry would have written is an input: the run does not rebuild it.
    """
    written = {target.physical for entry in plan.to_run for target in entry.targets}
    return tuple(sorted({read.physical for entry in plan.to_run for read in entry.reads} - written))


def read_fingerprints(physicals: Iterable[str], source: FingerprintSource) -> dict[str, InputFingerprint]:
    """Fingerprint each table of ``physicals``; a source that raises records the table ``unreadable``."""
    taken: dict[str, InputFingerprint] = {}
    for physical in physicals:
        try:
            taken[physical] = source.fingerprint(physical)
        except Exception:  # noqa: BLE001 - the source is platform code; a failure is a state, not an error
            taken[physical] = InputFingerprint(physical, state=UNREADABLE)
    return taken


def take_fingerprints(plan: Plan, source: FingerprintSource) -> dict[str, InputFingerprint]:
    """Fingerprint every external input of ``plan``; a source that raises records the input ``unreadable``."""
    return read_fingerprints(external_inputs(plan), source)


@dataclass(frozen=True)
class FingerprintRecorder:
    """A source and a store: what :func:`bricksmith.runner.queue.freeze_plan` takes to record a new queue's inputs."""

    source: FingerprintSource
    store: FingerprintStore

    def record(self, plan: Plan, run_id: str, *, now: float) -> FingerprintRecord:
        """Take the plan's fingerprints at ``now`` (epoch seconds), save the record and return it."""
        taken = datetime.fromtimestamp(now, UTC).isoformat(timespec="seconds")
        record = FingerprintRecord(run_id, taken, plan, take_fingerprints(plan, self.source))
        self.store.save(record)
        return record


@dataclass(frozen=True)
class Rewritten:
    """An input that is not what it was: its fingerprints before and after, and the partition values that differ.

    ``changed`` is empty when either side has no partition counts: the rewrite cannot be placed in a period.
    """

    physical: str
    before: InputFingerprint
    after: InputFingerprint
    changed: tuple[str, ...] = ()

    @property
    def reason(self) -> str:
        """Say what differs, in one line."""
        if UNREADABLE in (self.before.state, self.after.state):
            return "could not be compared (a side was unreadable)"
        if self.before.state != self.after.state:
            return f"was {self.before.state}, is {self.after.state}"
        shown = f"; partitions {', '.join(self.changed)}" if self.changed else ""
        return f"version {self.before.version or '-'} is now {self.after.version or '-'}{shown}"

    def to_dict(self) -> dict[str, object]:
        """Return the serializable form."""
        return {
            "after": self.after.to_dict(), "before": self.before.to_dict(), "changed": list(self.changed),
            "physical": self.physical, "reason": self.reason,
        }  # fmt: skip


def changed_partitions(before: InputFingerprint, after: InputFingerprint) -> tuple[str, ...]:
    """Return the partition values whose row count differs or that exist on one side only; empty without counts."""
    if not before.partitions or not after.partitions:
        return ()
    values = set(before.partitions) | set(after.partitions)
    return tuple(sorted(v for v in values if before.partitions.get(v) != after.partitions.get(v)))


def _differs(before: InputFingerprint, after: InputFingerprint) -> bool:
    if UNREADABLE in (before.state, after.state) or before.state != after.state:
        return True
    if before.version != after.version:
        return True
    return not before.version and before.partitions != after.partitions


def compare(record: FingerprintRecord, current: Mapping[str, InputFingerprint]) -> tuple[Rewritten, ...]:
    """Return the recorded inputs whose ``current`` fingerprint is not the recorded one, in table order.

    An input is rewritten when its version differs, its state changed, a side was unreadable, or (with no version on
    either side) its partition counts differ. An input absent from ``current`` counts as unreadable.
    """
    found: list[Rewritten] = []
    for physical, before in sorted(record.inputs.items()):
        after = current.get(physical) or InputFingerprint(physical, state=UNREADABLE)
        if _differs(before, after):
            found.append(Rewritten(physical, before, after, changed_partitions(before, after)))
    return tuple(found)


@dataclass(frozen=True)
class Dependent:
    """One plan entry to rerun and why: the input it reads that was rewritten, or the entry it follows."""

    task_id: str
    period: str
    segments: tuple[tuple[str, tuple[str, ...]], ...]
    because: str

    def to_dict(self) -> dict[str, object]:
        """Return the serializable form."""
        return {
            "because": self.because, "period": self.period, "segments": {k: list(v) for k, v in self.segments},
            "task_id": self.task_id,
        }  # fmt: skip


def _touches(entry: PlanEntry, change: Rewritten) -> bool:
    """Tell whether ``change`` can alter what ``entry`` builds.

    An entry with a period is touched by a rewrite placed in partitions only when one of them falls inside its period;
    a rewrite that cannot be placed (no counts, values that are not dates, or a table version on either side) touches
    every reader: a new version may replace a partition in place and keep its row count, so counts place a rewrite only
    when they are the sole evidence.
    """
    if (
        entry.period is None
        or change.before.version
        or change.after.version
        or not change.changed
        or not all(_ISO_DATE.fullmatch(v) for v in change.changed)
    ):
        return True
    return any(entry.period.start.isoformat() <= v <= entry.period.end.isoformat() for v in change.changed)


def dependents(plan: Plan, rewritten: Collection[Rewritten]) -> tuple[Dependent, ...]:
    """Return the run entries to rerun when ``rewritten`` inputs changed: their readers and everything downstream.

    A reader is a run entry that reads a rewritten table (narrowed to the periods the rewrite touches); an entry that
    depends on a dependent, within the plan, is a dependent too. The order is the plan's.
    """
    changes = {c.physical: c for c in rewritten}
    why: dict[str, str] = {}
    for entry in plan.to_run:
        hit = [
            read.physical
            for read in entry.reads
            if read.physical in changes and _touches(entry, changes[read.physical])
        ]
        if hit:
            why[entry.task_id] = f"reads {hit[0]}, rewritten since the run opened"
    grown = True
    while grown:
        grown = False
        for entry in plan.to_run:
            upstream = next((d for d in entry.depends_on if d in why), "")
            if upstream and entry.task_id not in why:
                why[entry.task_id] = f"follows {upstream}"
                grown = True
    return tuple(
        Dependent(e.task_id, e.period.key if e.period else "", e.segments, why[e.task_id])
        for e in plan.to_run
        if e.task_id in why
    )


def stale_plan(plan: Plan, redo: Collection[str], graph: TaskGraph) -> Plan:
    """Plan only the entries ``redo``: a fresh plan, with no grants, that ``run apply --plan`` runs once authorized.

    It mirrors :func:`bricksmith.runner.replay.replay_plan`: the roots are the tasks to redo, every other run entry of
    ``plan`` is marked done (listed as skipped, so its dependents are satisfied), and the filters, direction, read
    fallback, segments and periods of the original selection are kept; a batch plan keeps only the period ends of the
    entries to redo. A staged run is refused: its rerun would need its staging rule.
    """
    s = plan.selection
    if s.staging:
        msg = "a staged run cannot be re-planned from fingerprints: plan its rerun with its staging rule"
        raise PlanError(msg)
    chosen = set(redo)
    if not chosen:
        msg = "nothing to plan: no entry depends on a rewritten input"
        raise PlanError(msg)
    others = [e.task_id for e in plan.to_run if e.task_id not in chosen]
    options = {
        "roots": tuple(dict.fromkeys(glob.escape(task.partition("@")[0]) for task in sorted(chosen))),
        "include": s.include,
        "exclude": s.exclude,
        "upstream": s.upstream,
        "downstream": False,
        "include_static": s.include_static,
        "partial": s.partial,
        "done": (*s.done, *others),
        "present": s.present,
        "fallback": dict(s.fallback),
        "segments": dict(s.segments),
    }
    if s.batch:
        ends = sorted({task.partition("@")[2] for task in chosen if "@" in task})
        return build_batch_plan(graph, [date.fromisoformat(end) for end in ends], **options)
    return build_plan(
        graph,
        period=date.fromisoformat(s.period) if s.period else None,
        period_exact=s.period_exact,
        today=date.fromisoformat(s.today) if s.today else None,
        **options,
    )


__all__ = [
    "DEFAULT_DIR",
    "MAX_PARTITIONS",
    "MISSING",
    "OK",
    "UNREADABLE",
    "Dependent",
    "FileFingerprintStore",
    "FingerprintRecord",
    "FingerprintRecorder",
    "FingerprintSource",
    "FingerprintStore",
    "InputFingerprint",
    "MemoryFingerprintStore",
    "Rewritten",
    "changed_partitions",
    "compare",
    "dependents",
    "external_inputs",
    "read_fingerprints",
    "stale_plan",
    "take_fingerprints",
]
