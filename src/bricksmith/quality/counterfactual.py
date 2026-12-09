"""Run one task at two code revisions on identical frozen inputs and gate what each one writes.

Each revision is exported from Git (``git archive``, read-only) into a temporary directory, planned for the one task
with the same reference date and run through the common runner. Every input either plan binds is frozen once, before
both runs: pinned at its Delta version when a versioned store reports one, else read once and materialized. Writes
are captured in memory, never applied, and each captured output is compared A against B on its declared key.
"""

from __future__ import annotations

import copy
import io
import subprocess
import tarfile
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from bricksmith.errors import EXIT_RUN_FAILED
from bricksmith.plan.model import Authorization
from bricksmith.quality.compare import compare, is_frame, plan_for_frames
from bricksmith.quality.errors import QualityError
from bricksmith.quality.plan import plan_comparison
from bricksmith.quality.regression import GatePolicy, RegressionReport, build_regression_report

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence
    from datetime import date

    from bricksmith.context import ExecutionContext
    from bricksmith.plan.model import Plan, PlanEntry
    from bricksmith.quality.plan import Tolerance
    from bricksmith.quality.report import ComparisonReport
    from bricksmith.runner.io import TableIO
    from bricksmith.runner.report import RunReport

PINNED, MATERIALIZED = "pinned", "materialized"
_GIT_TIMEOUT = 120
_ROW_TYPES = {bool: "boolean", int: "bigint", float: "double", str: "string"}


class VersionedStore(Protocol):
    """What pinning needs from a store (``bricksmith.experiments.ExperimentStore`` satisfies it)."""

    def version(self, physical: str) -> int | None:
        """Return the latest table version, or None when it has none."""
        ...

    def read_version(self, physical: str, version: int) -> object:
        """Return the table as of ``version``."""
        ...


def _git(cwd: Path, *argv: str) -> bytes:
    try:
        done = subprocess.run(  # noqa: S603 - fixed argv, no shell
            ["git", *argv],  # noqa: S607 - git from PATH, as the provenance helpers do
            cwd=cwd,
            capture_output=True,
            check=False,
            timeout=_GIT_TIMEOUT,
        )
    except (OSError, subprocess.SubprocessError) as error:
        msg = f"git {' '.join(argv)} could not run: {error}"
        raise QualityError(msg) from error
    if done.returncode != 0:
        msg = f"git {' '.join(argv)} failed: {done.stderr.decode(errors='replace').strip()}"
        raise QualityError(msg)
    return done.stdout


def resolve_revision(project: Path | str, revision: str) -> str:
    """Return the full commit ``revision`` names in the repository holding ``project``."""
    if not revision.strip() or revision.startswith("-"):
        msg = f"bad revision {revision!r}"
        raise QualityError(msg)
    return _git(Path(project), "rev-parse", "--verify", "--quiet", f"{revision}^{{commit}}").decode().strip()


def export_revision(project: Path | str, commit: str, destination: Path) -> Path:
    """Extract the project's tree at ``commit`` under ``destination`` and return the exported project root."""
    root = Path(project)
    prefix = _git(root, "rev-parse", "--show-prefix").decode().strip()
    top = Path(_git(root, "rev-parse", "--show-toplevel").decode().strip())
    data = _git(top, "archive", "--format=tar", commit, "--", prefix or ".")
    destination.mkdir(parents=True, exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(data)) as archive:
        archive.extractall(destination, filter="data")
    return destination / prefix


def materialize(data: object) -> object:
    """Freeze a read: a Spark DataFrame is checkpointed eagerly, anything else deep-copied."""
    if is_frame(data) and hasattr(data, "localCheckpoint"):
        return data.localCheckpoint(eager=True)  # type: ignore[attr-defined]
    return copy.deepcopy(data)


@dataclass(frozen=True)
class FrozenInput:
    """How one input was frozen: ``pinned`` at a version or ``materialized`` once."""

    physical: str
    mode: str
    version: int | None = None

    def to_dict(self) -> dict[str, object]:
        """Return the serializable form."""
        return {"mode": self.mode, "physical": self.physical, "version": self.version}


class FrozenInputs:
    """Serve the declared reads of both runs from one frozen state; any other read is refused."""

    def __init__(
        self,
        base: TableIO,
        physicals: Sequence[str],
        *,
        store: VersionedStore | None = None,
        freeze: Callable[[object], object] = materialize,
    ) -> None:
        """Resolve every input once: a version when ``store`` has one, else a materialized read of ``base``."""
        self.base = base
        self.store = store
        self._lock = threading.Lock()
        self._held: dict[str, object] = {}
        self.inputs: dict[str, FrozenInput] = {}
        for physical in sorted(set(physicals)):
            version = store.version(physical) if store is not None else None
            if version is not None:
                self.inputs[physical] = FrozenInput(physical, PINNED, version)
            else:
                self._held[physical] = freeze(base.read(physical))
                self.inputs[physical] = FrozenInput(physical, MATERIALIZED)

    def read(self, physical: str) -> object:
        """Return the frozen state of a declared input."""
        found = self.inputs.get(physical)
        if found is None:
            msg = f"{physical!r} is not a declared input of the task at either revision; it cannot be frozen"
            raise QualityError(msg)
        if found.version is not None and self.store is not None:
            return self.store.read_version(physical, found.version)
        with self._lock:
            held = self._held[physical]
        return held if is_frame(held) else copy.deepcopy(held)


def _union(left: object, right: object) -> object:
    if is_frame(left) and is_frame(right):
        return left.unionByName(right)  # type: ignore[attr-defined]
    return [*left, *right]  # type: ignore[misc]


class CapturingIO:
    """Table I/O of one revision's run: reads come from the frozen inputs, writes are kept and never applied."""

    def __init__(self, frozen: FrozenInputs) -> None:
        """Read through ``frozen``; ``outputs`` holds the data written per physical name."""
        self.frozen = frozen
        self.outputs: dict[str, object] = {}
        self.operations: dict[str, list[str]] = {}
        self._lock = threading.Lock()

    def __getattr__(self, name: str) -> Any:  # noqa: ANN401 - forwards backend attributes such as ``spark``
        """Forward anything else (for example ``spark``) to the live backend."""
        return getattr(self.frozen.base, name)

    def read(self, physical: str) -> object:
        """Return the frozen input."""
        return self.frozen.read(physical)

    def write(
        self,
        physical: str,
        data: object,
        *,
        operation: str,
        options: Mapping[str, object] | None = None,  # noqa: ARG002 - interface
    ) -> None:
        """Keep ``data``: an ``append`` adds to what this run already wrote there, anything else replaces it."""
        with self._lock:
            earlier = self.outputs.get(physical)
            self.outputs[physical] = _union(earlier, data) if operation == "append" and earlier is not None else data
            self.operations.setdefault(physical, []).append(operation)


@dataclass(frozen=True)
class RevisionRun:
    """One side of the counterfactual: the commit, its run report and what it wrote."""

    label: str
    revision: str
    commit: str
    report: RunReport
    writes: Mapping[str, tuple[str, ...]]

    def to_dict(self) -> dict[str, object]:
        """Return the serializable form."""
        state = next((r.state for r in self.report.results), "not-run")
        return {
            "commit": self.commit,
            "ok": self.report.ok,
            "revision": self.revision,
            "state": state,
            "writes": {k: list(v) for k, v in sorted(self.writes.items())},
        }


@dataclass(frozen=True)
class CounterfactualResult:
    """Both runs, the frozen inputs and the gated regression report."""

    task: str
    period: str
    inputs: tuple[FrozenInput, ...]
    runs: tuple[RevisionRun, RevisionRun]
    report: RegressionReport

    @property
    def ok(self) -> bool:
        """Whether both runs succeeded."""
        return all(run.report.ok for run in self.runs)

    @property
    def exit_code(self) -> int:
        """``EXIT_RUN_FAILED`` when a run failed, else the gate's code."""
        return self.report.exit_code if self.ok else EXIT_RUN_FAILED

    def to_dict(self) -> dict[str, object]:
        """Return the serializable form."""
        return {
            "inputs": [i.to_dict() for i in self.inputs],
            "period": self.period,
            "regression": self.report.to_dict(),
            "runs": {run.label: run.to_dict() for run in self.runs},
            "task": self.task,
        }

    def to_text(self) -> str:
        """Return a short human-readable summary."""
        lines = [f"counterfactual {self.task} at {self.period}"]
        lines += [f"  {r.label}: {r.commit[:12]} ({r.revision}) {r.to_dict()['state']}" for r in self.runs]
        lines += [
            f"  input {i.physical}: {i.mode}" + (f" v{i.version}" if i.version is not None else "") for i in self.inputs
        ]
        return "\n".join([*lines, self.report.to_text()])


def _plan(root: Path, task: str, period: date, context: ExecutionContext, commit: str) -> tuple[Plan, PlanEntry]:
    from bricksmith.graph.build import load_graph  # noqa: PLC0415 - the graph loads only when a counterfactual runs
    from bricksmith.plan.build import build_plan  # noqa: PLC0415

    graph = load_graph(root, context=context, today=period)
    plan = build_plan(graph, roots=[task], upstream=False, partial=True, period=period, today=period)
    entry = next((e for e in plan.to_run if e.task_id == task), None)
    if entry is None or plan.errors:
        reasons = "; ".join(i.message for i in plan.errors) or f"no task {task!r} runs"
        msg = f"cannot run {task!r} at {commit[:12]}: {reasons}"
        raise QualityError(msg)
    grants = [Authorization(t.physical, t.operations) for t in entry.targets if t.protected]
    return (plan.authorize(*grants) if grants else plan), entry


def _rows_schema(rows: Sequence[Mapping[str, object]], declared: object) -> dict[str, str]:
    if isinstance(declared, list):
        return {str(c["name"]): str(c["type"]) for c in declared if isinstance(c, dict)}  # pyright: ignore[reportUnknownVariableType, reportUnknownArgumentType]
    schema: dict[str, str] = {}
    for row in rows:
        for column, value in row.items():
            if value is not None:
                schema.setdefault(column, _ROW_TYPES.get(type(value), "string"))
    for row in rows:
        for column in row:
            schema.setdefault(column, "string")
    return schema


def _compare_output(  # noqa: PLR0913 - one keyword per comparison setting
    physical: str,
    left: object,
    right: object,
    keys: Sequence[str],
    options: Mapping[str, object],
    *,
    tolerances: Mapping[str, Tolerance] | None,
    default_tolerance: Tolerance | None,
    sample_limit: int | None,
) -> ComparisonReport:
    names = {"left_name": f"{physical}@a", "right_name": f"{physical}@b"}
    if is_frame(left) and is_frame(right):
        plan = plan_for_frames(left, right, keys, tolerances=tolerances, default_tolerance=default_tolerance, **names)
    else:
        declared = options.get("schema")
        plan = plan_comparison(
            _rows_schema(left, declared),  # type: ignore[arg-type]
            _rows_schema(right, declared),  # type: ignore[arg-type]
            keys,
            tolerances=tolerances,
            default_tolerance=default_tolerance,
            left=names["left_name"],
            right=names["right_name"],
        )
    return compare(left, right, plan, sample_limit=sample_limit)


def _keys(physical: str, options: Mapping[str, object], keys: Sequence[str]) -> tuple[str, ...]:
    if keys:
        return tuple(keys)
    declared = options.get("primary_key")
    found = (declared,) if isinstance(declared, str) else tuple(declared or ())  # type: ignore[arg-type]
    if not found:
        msg = f"{physical} declares no primary_key; pass --key to name the comparison key"
        raise QualityError(msg)
    return tuple(str(k) for k in found)


def run_counterfactual(  # noqa: PLR0913 - one keyword per documented setting
    project: Path | str,
    *,
    task: str,
    rev_a: str,
    rev_b: str,
    period: date,
    context: ExecutionContext,
    table_io: TableIO,
    store: VersionedStore | None = None,
    keys: Sequence[str] = (),
    tolerances: Mapping[str, Tolerance] | None = None,
    default_tolerance: Tolerance | None = None,
    policy: GatePolicy | None = None,
    sample_limit: int | None = None,
    freeze: Callable[[object], object] = materialize,
) -> CounterfactualResult:
    """Run ``task`` at ``rev_a`` and ``rev_b`` on the same frozen inputs and reference ``period`` and gate the outputs.

    Nothing is written through ``table_io``: it is only read, once per input, when ``store`` has no version for it.
    A target only one revision wrote fails the gate; a target with no declared ``primary_key`` needs ``keys``.
    """
    from bricksmith.runner.execute import run_plan  # noqa: PLC0415 - the runner loads only when a counterfactual runs

    root = Path(project)
    commits = (resolve_revision(root, rev_a), resolve_revision(root, rev_b))
    with tempfile.TemporaryDirectory(prefix="bricksmith-counterfactual-") as scratch:
        trees = [export_revision(root, c, Path(scratch) / label) for c, label in zip(commits, "ab", strict=True)]
        planned = [_plan(tree, task, period, context, c) for tree, c in zip(trees, commits, strict=True)]
        physicals = [r.physical for _, entry in planned for r in entry.reads if r.kind != "external"]
        frozen = FrozenInputs(table_io, physicals, store=store, freeze=freeze)
        runs: list[RevisionRun] = []
        captured: list[CapturingIO] = []
        for label, revision, commit, tree, (plan, _) in zip("ab", (rev_a, rev_b), commits, trees, planned, strict=True):
            capture = CapturingIO(frozen)
            report = run_plan(plan, project_root=tree, execution=context, table_io=capture, revision=commit)
            runs.append(
                RevisionRun(label, revision, commit, report, {k: tuple(v) for k, v in capture.operations.items()})
            )
            captured.append(capture)
        options = {t.physical: t.options for _, entry in planned for t in entry.targets}
        comparisons: dict[str, ComparisonReport] = {}
        failures: list[str] = []
        for physical in sorted(set(captured[0].outputs) | set(captured[1].outputs)):
            left, right = captured[0].outputs.get(physical), captured[1].outputs.get(physical)
            if left is None or right is None:
                failures.append(f"{physical}: written only at revision {'b' if left is None else 'a'}")
                continue
            comparisons[physical] = _compare_output(
                physical,
                left,
                right,
                _keys(physical, options.get(physical, {}), keys),
                options.get(physical, {}),
                tolerances=tolerances,
                default_tolerance=default_tolerance,
                sample_limit=sample_limit,
            )
        name = f"counterfactual {task} {commits[0][:12]}..{commits[1][:12]} {period.isoformat()}"
        report = build_regression_report(name, comparisons=comparisons, policy=policy)
        if failures:
            report = RegressionReport(
                report.name, report.comparisons, report.checks, report.policy, (*report.failures, *failures)
            )
    return CounterfactualResult(task, period.isoformat(), tuple(frozen.inputs.values()), (runs[0], runs[1]), report)


__all__ = [
    "MATERIALIZED",
    "PINNED",
    "CapturingIO",
    "CounterfactualResult",
    "FrozenInput",
    "FrozenInputs",
    "RevisionRun",
    "VersionedStore",
    "export_revision",
    "materialize",
    "resolve_revision",
    "run_counterfactual",
]
