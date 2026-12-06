"""Rename or move Delta tables from one map: a read-only plan, a running-job check, and a verified, resumable apply.

A *relocation map* (TOML or JSON) pairs source and target three-part names under ``moves``. A move inside one catalog
is an ``ALTER TABLE ... RENAME TO``: metadata only, so the table keeps its Delta history, grants and properties. A move
across catalogs cannot be a rename; it is refused unless the map sets ``allow_copy = true``, and is then a
``DEEP CLONE`` followed by dropping the source, which starts a new history (the plan says so).

:func:`plan_relocation` is Spark-free: it takes a probe of which names exist. :func:`running_dependents` asks a
workspace client which active job runs mention a moved name. :func:`apply_relocation` checks row counts and versions
around each move and records progress in a journal, so a re-run after a failure resumes where it stopped.
"""

from __future__ import annotations

import json
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from bricksmith.errors import PlanError, ValidationError
from bricksmith.storage.sql import quote

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping

RENAME = "rename"
COPY = "copy"

PENDING = "pending"
DONE = "done"
PARTIAL = "partial"
CONFLICT = "conflict"
MISSING = "missing"
BLOCKED = "blocked"

_PART = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_\-]*$")


class RelocationSpecError(ValidationError):
    """A relocation map is malformed: bad names, duplicate targets or chained moves."""

    code = "relocation_spec_error"


class RelocationBlockedError(PlanError):
    """The relocation cannot run: a move is blocked, conflicting or missing, or a dependent job is running."""

    code = "relocation_blocked"


class RelocationVerificationError(PlanError):
    """A move ran but its target failed the row-count or history check; the journal keeps the progress."""

    code = "relocation_verification_failed"


def _split(name: str) -> tuple[str, str, str]:
    parts = name.split(".")
    if len(parts) != 3 or not all(_PART.match(p) for p in parts):  # noqa: PLR2004 - catalog.schema.table
        msg = f"{name!r} is not a three-part table name (catalog.schema.table)"
        raise RelocationSpecError(msg)
    return parts[0], parts[1], parts[2]


@dataclass(frozen=True)
class Move:
    """One source to target pair and how it moves."""

    source: str
    target: str

    @property
    def strategy(self) -> str:
        """``rename`` inside one catalog, ``copy`` across catalogs."""
        return RENAME if _split(self.source)[0].lower() == _split(self.target)[0].lower() else COPY


@dataclass(frozen=True)
class RelocationMap:
    """A parsed relocation map."""

    moves: tuple[Move, ...]
    allow_copy: bool = False
    watch_jobs: tuple[str, ...] = ()

    @property
    def names(self) -> tuple[str, ...]:
        """Every source and target name, in map order."""
        return tuple(n for m in self.moves for n in (m.source, m.target))


def parse_relocation_map(data: Mapping[str, Any]) -> RelocationMap:
    """Validate a relocation-map mapping: ``moves``, optional ``allow_copy`` and ``watch_jobs``."""
    unknown = set(data) - {"moves", "allow_copy", "watch_jobs"}
    if unknown:
        msg = f"unknown relocation map keys: {', '.join(sorted(unknown))}"
        raise RelocationSpecError(msg)
    raw = data.get("moves")
    if not isinstance(raw, dict) or not raw:
        msg = "a relocation map needs a non-empty 'moves' table of source = target names"
        raise RelocationSpecError(msg)
    moves: list[Move] = []
    for source, target in raw.items():
        if not isinstance(target, str):
            msg = f"target of {source!r} must be a table name"
            raise RelocationSpecError(msg)
        _split(source)
        _split(target)
        if source.lower() == target.lower():
            msg = f"{source} moves to itself"
            raise RelocationSpecError(msg)
        moves.append(Move(source, target))
    targets = [m.target.lower() for m in moves]
    duplicated = sorted({t for t in targets if targets.count(t) > 1})
    if duplicated:
        msg = f"several moves share a target: {', '.join(duplicated)}"
        raise RelocationSpecError(msg)
    chained = sorted({m.source for m in moves if m.source.lower() in targets})
    if chained:
        msg = f"chained moves are not supported (a target is also a source): {', '.join(chained)}; use two maps"
        raise RelocationSpecError(msg)
    allow_copy = data.get("allow_copy", False)
    watch = data.get("watch_jobs", [])
    if not isinstance(allow_copy, bool):
        msg = "'allow_copy' must be true or false"
        raise RelocationSpecError(msg)
    if not isinstance(watch, list) or not all(isinstance(w, str) for w in watch):
        msg = "'watch_jobs' must be a list of job names"
        raise RelocationSpecError(msg)
    return RelocationMap(tuple(moves), allow_copy, tuple(watch))


def load_relocation_map(path: Path | str) -> RelocationMap:
    """Load a ``.toml`` or ``.json`` relocation map."""
    file = Path(path)
    try:
        text = file.read_text(encoding="utf-8")
        data = tomllib.loads(text) if file.suffix == ".toml" else json.loads(text)
    except (OSError, ValueError) as error:
        msg = f"cannot read {file.name}: {error}"
        raise RelocationSpecError(msg) from error
    if not isinstance(data, dict):
        msg = f"{file.name} must hold a table or an object"
        raise RelocationSpecError(msg)
    return parse_relocation_map(data)


def default_journal(map_path: Path | str) -> Path:
    """Return the journal path beside the map: ``<map stem>.journal.json``."""
    path = Path(map_path)
    return path.with_name(f"{path.stem}.journal.json")


# --- journal ---------------------------------------------------------------------------------------------------------


@dataclass
class Journal:
    """Per-move progress: the row count and version recorded before a move and the last finished step."""

    path: Path | None = None
    entries: dict[str, dict[str, Any]] = field(default_factory=dict)

    @classmethod
    def read(cls, path: Path | str | None) -> Journal:
        """Read the journal at ``path``; an absent file (or no path) is an empty journal."""
        if path is None:
            return cls()
        file = Path(path)
        if not file.exists():
            return cls(file)
        try:
            data = json.loads(file.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            msg = f"cannot read journal {file.name}: {error}"
            raise RelocationSpecError(msg) from error
        return cls(file, {str(k): dict(v) for k, v in data.get("moves", {}).items()})

    def get(self, move: Move) -> dict[str, Any]:
        """Return the entry of ``move`` (empty when it never started)."""
        entry = self.entries.get(move.source.lower(), {})
        return entry if entry.get("target", "").lower() == move.target.lower() else {}

    def record(self, move: Move, **fields: object) -> None:
        """Merge ``fields`` into the entry of ``move`` and write the journal."""
        entry = self.get(move) or {"source": move.source, "target": move.target}
        entry.update(fields)
        self.entries[move.source.lower()] = entry
        if self.path is not None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps({"moves": self.entries}, indent=2, sort_keys=True) + "\n", "utf-8")


# --- planning --------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class MoveStep:
    """One planned move: strategy, the state found, and what the move keeps."""

    source: str
    target: str
    strategy: str
    state: str
    reason: str = ""
    rows: int | None = None
    version: int | None = None

    @property
    def history(self) -> str:
        """``kept`` for a rename, ``lost`` for a copy."""
        return "kept" if self.strategy == RENAME else "lost"

    def to_dict(self) -> dict[str, object]:
        """Return the serializable form."""
        return {
            "source": self.source,
            "target": self.target,
            "strategy": self.strategy,
            "state": self.state,
            "history": self.history,
            "reason": self.reason,
            "rows": self.rows,
            "version": self.version,
        }


@dataclass(frozen=True)
class RunningJob:
    """An active job run that references a moved name."""

    job_id: int
    run_id: int | None
    name: str
    matched: tuple[str, ...]

    def to_dict(self) -> dict[str, object]:
        """Return the serializable form."""
        return {"job_id": self.job_id, "run_id": self.run_id, "name": self.name, "matched": list(self.matched)}


@dataclass(frozen=True)
class RelocationPlan:
    """The planned moves, the running dependents found, and whether the job check ran at all."""

    steps: tuple[MoveStep, ...]
    running: tuple[RunningJob, ...] = ()
    jobs_checked: bool = True

    @property
    def refusals(self) -> tuple[str, ...]:
        """Why apply would refuse; empty when it may run."""
        found = [f"{s.source} -> {s.target}: {s.state} ({s.reason})" for s in self.steps
                 if s.state in {CONFLICT, MISSING, BLOCKED}]  # fmt: skip
        found += [f"job {j.name} (run {j.run_id}) is running and references {', '.join(j.matched)}"
                  for j in self.running]  # fmt: skip
        if not self.jobs_checked:
            found.append("running jobs could not be checked (no workspace client)")
        return tuple(found)

    @property
    def ok(self) -> bool:
        """Whether apply may run."""
        return not self.refusals

    @property
    def pending(self) -> tuple[MoveStep, ...]:
        """The moves apply still has to do (pending or partial)."""
        return tuple(s for s in self.steps if s.state in {PENDING, PARTIAL})

    def to_dict(self) -> dict[str, object]:
        """Return the serializable form."""
        return {
            "ok": self.ok,
            "steps": [s.to_dict() for s in self.steps],
            "running": [j.to_dict() for j in self.running],
            "jobs_checked": self.jobs_checked,
            "refusals": list(self.refusals),
        }

    def to_text(self) -> str:
        """Return a human-readable listing."""
        lines = [
            f"{s.strategy:<6} {s.source} -> {s.target}  [{s.state}] history {s.history}"
            + (f"  rows={s.rows}" if s.rows is not None else "")
            + (f"  ({s.reason})" if s.reason else "")
            for s in self.steps
        ]
        lines += [f"refused: {r}" for r in self.refusals]
        return "\n".join(lines)


def plan_relocation(
    relocation: RelocationMap,
    exists: Callable[[str], bool],
    *,
    journal: Journal | None = None,
    stats: Callable[[str], tuple[int, int | None]] | None = None,
    running: Iterable[RunningJob] | None = (),
) -> RelocationPlan:
    """Plan every move from the names that exist now (read-only).

    ``exists`` probes a name; ``stats`` (optional) returns a source's row count and latest version for the listing;
    ``running`` is the output of :func:`running_dependents`, or ``None`` when the check could not run.
    """
    journal = journal or Journal()
    steps: list[MoveStep] = []
    for move in relocation.moves:
        strategy = move.strategy
        source, target = exists(move.source), exists(move.target)
        entry = journal.get(move)
        if strategy == COPY and not relocation.allow_copy:
            state, reason = BLOCKED, "a cross-catalog move copies the table and loses its history; set allow_copy"
        elif source and not target:
            state, reason = PENDING, ""
        elif not source and target:
            state, reason = DONE, "" if entry.get("step") == "verified" else "source absent and target present"
        elif source and target:
            if strategy == COPY and entry.get("step") == "cloned":
                state, reason = PARTIAL, "cloned; the source is dropped after verification"
            else:
                state, reason = CONFLICT, "the target already exists"
        else:
            state, reason = MISSING, "neither the source nor the target exists"
        if state == DONE and entry and entry.get("step") != "verified":
            state, reason = PARTIAL, "moved; verification pending"
        rows = version = None
        if stats is not None and state == PENDING:
            rows, version = stats(move.source)
        steps.append(MoveStep(move.source, move.target, strategy, state, reason, rows, version))
    found = None if running is None else tuple(running)
    return RelocationPlan(tuple(steps), found or (), found is not None)


# --- running jobs ----------------------------------------------------------------------------------------------------


def _as_dict(value: Any) -> Any:  # noqa: ANN401 - SDK dataclasses or plain mappings
    method = getattr(value, "as_dict", None)
    return method() if callable(method) else value


def _mentions(text: str, name: str) -> bool:
    lowered = text.lower()
    plain = name.lower()
    ticked = ".".join(f"`{p}`" for p in plain.split("."))
    return any(re.search(rf"(?<![\w.]){re.escape(form)}(?![\w`])", lowered) for form in (plain, ticked))


def running_dependents(workspace: Any, relocation: RelocationMap) -> tuple[RunningJob, ...]:  # noqa: ANN401
    """Active job runs whose job settings mention a source or target name, or whose job is in ``watch_jobs``.

    Reads ``jobs.list_runs(active_only=True)`` and ``jobs.get`` once per distinct job; nothing changes.
    """
    watched = {w.lower() for w in relocation.watch_jobs}
    seen: dict[int, RunningJob | None] = {}
    found: list[RunningJob] = []
    for run in workspace.jobs.list_runs(active_only=True):
        job_id = getattr(run, "job_id", None)
        if job_id is None or job_id in seen:
            continue
        job = workspace.jobs.get(job_id)
        settings = _as_dict(getattr(job, "settings", None)) or {}
        name = str(settings.get("name", "")) if isinstance(settings, dict) else ""
        text = json.dumps(settings, default=str, sort_keys=True)
        matched = tuple(n for n in relocation.names if _mentions(text, n))
        if name.lower() in watched:
            matched = (*matched, f"watch_jobs:{name}")
        hit = RunningJob(int(job_id), getattr(run, "run_id", None), name, matched) if matched else None
        seen[job_id] = hit
        if hit is not None:
            found.append(hit)
    return tuple(found)


# --- Spark adapter ---------------------------------------------------------------------------------------------------


def table_exists(spark: Any, name: str) -> bool:  # noqa: ANN401 - Spark session
    """Whether ``name`` exists (read-only)."""
    return bool(spark.catalog.tableExists(name))


def table_stats(spark: Any, name: str) -> tuple[int, int | None]:  # noqa: ANN401 - Spark session
    """Row count and latest Delta version of ``name`` (read-only)."""
    rows = int(spark.sql(f"SELECT COUNT(*) FROM {quote(name)}").collect()[0][0])
    return rows, _latest_version(spark, name)


def _latest_version(spark: Any, name: str) -> int | None:  # noqa: ANN401 - Spark session
    found = spark.sql(f"DESCRIBE HISTORY {quote(name)} LIMIT 1").collect()
    return int(found[0]["version"]) if found else None


def _history_has(spark: Any, name: str, version: int) -> bool:  # noqa: ANN401 - Spark session
    found = spark.sql(f"DESCRIBE HISTORY {quote(name)}").collect()
    return any(int(r["version"]) == version for r in found)


def plan_live(
    spark: Any,  # noqa: ANN401 - Spark session
    relocation: RelocationMap,
    *,
    workspace: Any = None,  # noqa: ANN401 - WorkspaceClient or a fake
    journal: Journal | None = None,
) -> RelocationPlan:
    """Plan against the live catalog: existence, source stats and running dependents (read-only)."""
    running = running_dependents(workspace, relocation) if workspace is not None else None
    return plan_relocation(
        relocation,
        lambda n: table_exists(spark, n),
        journal=journal,
        stats=lambda n: table_stats(spark, n),
        running=running,
    )


def _verify(spark: Any, step: MoveStep, entry: Mapping[str, Any]) -> None:  # noqa: ANN401 - Spark session
    rows = int(spark.sql(f"SELECT COUNT(*) FROM {quote(step.target)}").collect()[0][0])
    expected = entry.get("rows")
    if expected is not None and rows != int(expected):
        msg = f"{step.target}: {rows} rows after the move, {expected} before"
        raise RelocationVerificationError(msg)
    version = entry.get("version")
    if step.strategy == RENAME and version is not None and not _history_has(spark, step.target, int(version)):
        msg = f"{step.target}: Delta history no longer holds version {version} of {step.source}"
        raise RelocationVerificationError(msg)


def apply_relocation(
    spark: Any,  # noqa: ANN401 - Spark session
    plan: RelocationPlan,
    journal: Journal,
    *,
    reporter: Callable[[str], None] | None = None,
) -> tuple[MoveStep, ...]:
    """Run the pending and partial moves of ``plan`` in order, verifying each; return the moves that ran.

    Refuses before any change when the plan has a refusal. A failure leaves the journal at the failing move, so
    planning again with the same journal resumes.
    """
    if not plan.ok:
        msg = "relocation refused, nothing was changed: " + "; ".join(plan.refusals)
        raise RelocationBlockedError(msg)
    done: list[MoveStep] = []
    for step in plan.pending:
        move = Move(step.source, step.target)
        entry = journal.get(move)
        if step.state == PENDING:
            rows, version = table_stats(spark, step.source)
            journal.record(move, strategy=step.strategy, rows=rows, version=version, step="started")
            if reporter is not None:
                reporter(f"{step.strategy} {step.source} -> {step.target}")
            if step.strategy == RENAME:
                spark.sql(f"ALTER TABLE {quote(step.source)} RENAME TO {quote(step.target)}")
                journal.record(move, step="moved")
            else:
                spark.sql(f"CREATE TABLE {quote(step.target)} DEEP CLONE {quote(step.source)}")
                journal.record(move, step="cloned")
            entry = journal.get(move)
        _verify(spark, step, entry)
        if step.strategy == COPY and table_exists(spark, step.source):
            spark.sql(f"DROP TABLE {quote(step.source)}")
        journal.record(move, step="verified")
        done.append(step)
    return tuple(done)
