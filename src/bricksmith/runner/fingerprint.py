"""Input fingerprints: what a run's external inputs looked like when it opened, kept to list the minimal rerun later.

The *external inputs* of a plan are the tables its ``run`` entries read that no entry of the same plan writes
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

import json
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from bricksmith.errors import UsageError
from bricksmith.plan import Plan

if TYPE_CHECKING:
    from collections.abc import Mapping

#: The input was read and its version is recorded.
OK = "ok"
#: The input table did not exist.
MISSING = "missing"
#: The source failed on the input; it is always counted as rewritten.
UNREADABLE = "unreadable"
#: The most distinct partition values whose counts are recorded; a table with more records none.
MAX_PARTITIONS = 400
RECORD_VERSION = 1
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

    def _path(self, run_id: str) -> Path:
        if not _RUN_ID.fullmatch(run_id) or ".." in run_id:
            msg = f"run id {run_id!r} cannot name a fingerprint file: use letters, digits and . _ = -"
            raise UsageError(msg)
        return self.directory / f"{run_id}.json"

    def save(self, record: FingerprintRecord) -> None:
        """Write the record, replacing the run's earlier one."""
        path = self._path(record.run_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(record.to_json(), encoding="utf-8")

    def load(self, run_id: str) -> FingerprintRecord | None:
        """Return the run's record, or ``None`` when the file is absent."""
        path = self._path(run_id)
        return FingerprintRecord.from_json(path.read_text(encoding="utf-8")) if path.is_file() else None


def external_inputs(plan: Plan) -> tuple[str, ...]:
    """Return the tables the plan's run entries read that no entry of the plan writes, sorted."""
    written = {target.physical for entry in plan.entries for target in entry.targets}
    return tuple(sorted({read.physical for entry in plan.to_run for read in entry.reads} - written))


def take_fingerprints(plan: Plan, source: FingerprintSource) -> dict[str, InputFingerprint]:
    """Fingerprint every external input of ``plan``; a source that raises records the input ``unreadable``."""
    taken: dict[str, InputFingerprint] = {}
    for physical in external_inputs(plan):
        try:
            taken[physical] = source.fingerprint(physical)
        except Exception:  # noqa: BLE001 - the source is platform code; a failure is a state, not an error
            taken[physical] = InputFingerprint(physical, state=UNREADABLE)
    return taken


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


__all__ = [
    "DEFAULT_DIR",
    "MAX_PARTITIONS",
    "MISSING",
    "OK",
    "UNREADABLE",
    "FileFingerprintStore",
    "FingerprintRecord",
    "FingerprintRecorder",
    "FingerprintSource",
    "FingerprintStore",
    "InputFingerprint",
    "MemoryFingerprintStore",
    "external_inputs",
    "take_fingerprints",
]
