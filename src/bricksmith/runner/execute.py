"""Plan execution: bounded concurrency, retries, dependent blocking and dry-run."""

from __future__ import annotations

import json
import math
import time
import uuid
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING

from bricksmith.errors import BricksmithError, ConfigError, PlanError, ValidationError
from bricksmith.features.record import collecting
from bricksmith.ops.events import (
    MISSING_INPUT,
    RUN_FINISHED,
    RUN_STARTED,
    TASK_FINISHED,
    TASK_RETRY,
    TASK_STARTED,
    events_of_run,
)
from bricksmith.ops.runlog import process_identity
from bricksmith.plan.build import DEFAULT_OPERATION, check_authorization, validate_plan
from bricksmith.plan.model import RUN, PlanEntry
from bricksmith.runner.context import TaskContext
from bricksmith.runner.inputs import check_inputs, period_slices
from bricksmith.runner.loader import load_task_class
from bricksmith.runner.report import BLOCKED, FAILED, NOT_RUN, SKIPPED, SUCCEEDED, RunReport, TaskResult
from bricksmith.runner.retry_class import (
    DETERMINISTIC_CONDITIONS,
    deterministic_condition,
    deterministic_diagnosis,
    diagnosis,
    is_out_of_memory,
)
from bricksmith.runner.schedule import pick, remaining_paths, weight_of
from bricksmith.storage.provenance import code_revision
from bricksmith.tasks.declaration import COMBINES_PARTITIONS, SLICEABLE
from bricksmith.tasks.monitors import ModelMonitor, StabilityMonitor

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    from bricksmith.context import ExecutionContext
    from bricksmith.features.record import EngineChoice
    from bricksmith.graph.model import TaskGraph
    from bricksmith.monitor.stability.config import NotifyPolicy
    from bricksmith.monitor.stability.incident import Upstream
    from bricksmith.ops.events import EventSink, RunEvents
    from bricksmith.ops.notify import AlertNotifier
    from bricksmith.plan.model import Plan
    from bricksmith.protection import PrincipalLookup
    from bricksmith.runner.inputs import InputInspector, InputProblem
    from bricksmith.runner.io import ExternalProvider, TableIO
    from bricksmith.runner.metrics import SparkMetrics
    from bricksmith.runner.milestones import MilestoneGate
    from bricksmith.sandbox.tag import SandboxTag
    from bricksmith.tasks.base import Task

    type Loader = Callable[[Path, str, str], type[Task]]


@dataclass(frozen=True)
class RetryPolicy:
    """Attempts per task and the wait before each retry.

    ``BricksmithError``, out-of-memory and deterministic failures (an error condition in ``deterministic``, by default
    :data:`~bricksmith.runner.retry_class.DETERMINISTIC_CONDITIONS`) are never retried.
    """

    max_attempts: int = 1
    delay: float = 0.0
    backoff: float = 2.0
    deterministic: tuple[str, ...] = DETERMINISTIC_CONDITIONS

    def __post_init__(self) -> None:
        """Reject a policy that would never run a task."""
        if self.max_attempts < 1 or self.delay < 0 or self.backoff < 1:
            msg = "retry policy needs max_attempts >= 1, delay >= 0 and backoff >= 1"
            raise ValidationError(msg)


def _error(error: BaseException) -> dict[str, str]:
    code = error.code if isinstance(error, BricksmithError) else type(error).__name__
    return {"code": code, "message": str(error), "type": type(error).__name__}


@dataclass(frozen=True)
class _Worker:
    """Run-wide settings of the task worker; calling it executes one entry with retries."""

    root: Path
    execution: ExecutionContext
    table_io: TableIO
    granted: frozenset[tuple[str, str]]
    retry: RetryPolicy
    loader: Loader
    sleep: Callable[[float], None]
    externals: ExternalProvider | None = None
    events: RunEvents | None = None
    run_id: str = ""
    notifier: AlertNotifier | None = None
    notify: NotifyPolicy | None = None
    reprocess: tuple[str, ...] = ()
    incidents: dict[str, tuple[Upstream, ...]] = field(default_factory=dict)
    input_inspector: InputInspector | None = None
    slices: Mapping[str, tuple[str, str]] = field(default_factory=dict)
    plan_fingerprint: str = ""
    revision: str = ""
    sandbox: Mapping[str, str] | None = None
    spark_metrics: SparkMetrics | None = None

    def __call__(self, entry: PlanEntry) -> TaskResult:
        tracking = self.spark_metrics.begin(entry.task_id, self.run_id) if self.spark_metrics is not None else None
        try:
            result = self._execute(entry)
        finally:
            if tracking is not None:
                tracking.release()
        if tracking is not None and result.attempts > 0:
            result = replace(result, spark=tracking.row(attempts=result.attempts, seconds=result.seconds))
        if self._not_representative(entry, result):
            result = replace(result, representative=False)
        _emit_finished(self.events, entry, result)
        return result

    def _not_representative(self, entry: PlanEntry, result: TaskResult) -> bool:
        """Tell whether a succeeded task that combines partitions ran under a slice that is not ``all``."""
        chosen = self.execution.slice
        return (
            result.state == SUCCEEDED
            and entry.slice_mode == COMBINES_PARTITIONS
            and chosen is not None
            and not chosen.everything
        )

    def _execute(self, entry: PlanEntry) -> TaskResult:
        started = time.monotonic()
        events = self.events
        try:
            cls = self.loader(self.root, entry.path, entry.cls)
        except Exception as error:  # noqa: BLE001 - any import failure is a task failure
            return TaskResult(
                entry.task_id, FAILED, "import failed", 0, _error(error), seconds=time.monotonic() - started
            )
        try:
            _check_declaration(cls, entry)
        except ValidationError as error:
            return TaskResult(
                entry.task_id, FAILED, "declaration changed", 0, _error(error), seconds=time.monotonic() - started
            )
        if (stopped := self._guard_inputs(entry, started) or self._seed(entry, started)) is not None:
            return stopped
        attempts = 0
        wait_for = self.retry.delay
        while True:
            attempts += 1
            if events:
                events.emit(
                    TASK_STARTED, task_id=entry.task_id, attempt=attempts, targets=_targets(entry),
                    fields={"process": process_identity()},
                )  # fmt: skip
            provenance = {
                "task": entry.task_id, "run": self.run_id, "plan": self.plan_fingerprint, "revision": self.revision,
                **_coverage(entry, self.execution),
            }  # fmt: skip
            ctx = TaskContext(
                entry, self.execution, self.table_io, self.granted, self.externals,
                reprocess=self.reprocess, provenance=provenance, sandbox=self.sandbox,
            )  # fmt: skip
            choices: list[EngineChoice] = []
            try:
                with collecting() as choices:
                    cls().run(ctx)
            except Exception as error:  # noqa: BLE001 - task code may raise anything
                if (
                    is_out_of_memory(error)
                    or attempts >= self.retry.max_attempts
                    or isinstance(error, BricksmithError)
                    or deterministic_condition(error, self.retry.deterministic) is not None
                ):
                    return self._raised(entry, error, ctx, attempts, started, _engines(choices))
                if events:
                    events.emit(
                        TASK_RETRY, task_id=entry.task_id, attempt=attempts, error=error, targets=_targets(entry)
                    )
                self.sleep(wait_for)
                wait_for *= self.retry.backoff
            else:
                return self._observe(cls, entry, ctx, attempts, started, engines=_engines(choices))

    def _raised(  # noqa: PLR0913, PLR0917 - the facts of one failed attempt
        self,
        entry: PlanEntry,
        error: Exception,
        ctx: TaskContext,
        attempts: int,
        started: float,
        engines: tuple[Mapping[str, object], ...],
    ) -> TaskResult:
        """Return the ``failed`` result of a task whose error ends its attempts, diagnosing memory and determinism."""
        if is_out_of_memory(error):
            reason, record = "out of memory", diagnosis(error, self.execution.compute, attempts)
        elif (condition := deterministic_condition(error, self.retry.deterministic)) is not None:
            reason, record = "deterministic failure", deterministic_diagnosis(error, condition, attempts)
        else:
            reason, record = "task raised", _error(error)
        return TaskResult(
            entry.task_id, FAILED, reason, attempts, record, (), tuple(ctx.writes), time.monotonic() - started,
            feature_engines=engines,
        )  # fmt: skip

    def _seed(self, entry: PlanEntry, started: float) -> TaskResult | None:
        """Copy each staged target's consumed table to its staging name before the task runs; a failure fails it."""
        staged = [(t.staged_from, t.physical) for t in entry.targets if t.staged_from]
        if not staged:
            return None
        stage = getattr(self.table_io, "stage", None)
        if not callable(stage):
            backend = type(self.table_io).__name__
            error = ConfigError(f"{backend} cannot stage tables; a staged run needs a table backend with stage()")
            return TaskResult(
                entry.task_id, FAILED, "staging failed", 0, _error(error), seconds=time.monotonic() - started
            )
        try:
            for source, staging in staged:
                stage(source, staging)
        except Exception as error:  # noqa: BLE001 - any seeding failure fails the task before it runs
            return TaskResult(
                entry.task_id, FAILED, "staging failed", 0, _error(error), seconds=time.monotonic() - started
            )
        return None

    def _guard_inputs(self, entry: PlanEntry, started: float) -> TaskResult | None:
        """Return the ``blocked`` result when a declared input is missing or empty, else ``None``."""
        if self.input_inspector is None:
            return None
        problems = check_inputs(entry, self.input_inspector, self.slices)
        return _blocked_by_inputs(entry, problems, time.monotonic() - started) if problems else None

    def _observe(  # noqa: PLR0913 - the task class and what its run produced
        self,
        cls: type[Task],
        entry: PlanEntry,
        ctx: TaskContext,
        attempts: int,
        started: float,
        *,
        engines: tuple[dict[str, object], ...] = (),
    ) -> TaskResult:
        """Run the checks of a ``StabilityMonitor`` or ``ModelMonitor`` task after it succeeded; a gate may fail it."""
        stability: tuple[dict[str, object], ...] = ()
        models: tuple[dict[str, object], ...] = ()
        reason, failure = "", None
        if issubclass(cls, StabilityMonitor):
            from bricksmith.monitor.stability.hook import incidents_of, run_stability  # noqa: PLC0415 - declaring

            seen = tuple(u for d in entry.depends_on for u in self.incidents.get(d, ()))
            found, failure = run_stability(ctx, self.run_id, self.notifier, self.notify, self.root, upstream=seen)
            self.incidents[entry.task_id] = incidents_of(
                found
            )  # read by the dependents, which start after this returns
            stability = tuple(o.to_dict() for o in found)
            reason = "stability check failed" if failure else ""
        if issubclass(cls, ModelMonitor):
            from bricksmith.monitor.model.hook import run_model_monitoring  # noqa: PLC0415 - only for declaring tasks

            measured, model_failure = run_model_monitoring(ctx, self.run_id, self.root)
            models = tuple(o.to_dict() for o in measured)
            if failure is None and model_failure is not None:
                reason, failure = "model monitoring check failed", model_failure
        state, error = (FAILED, _error(failure)) if failure is not None else (SUCCEEDED, None)
        return TaskResult(
            entry.task_id, state, reason, attempts, error, (), tuple(ctx.writes), time.monotonic() - started,
            stability, models, engines,
        )  # fmt: skip


def _blocked_by_inputs(entry: PlanEntry, problems: Sequence[InputProblem], seconds: float) -> TaskResult:
    """Return the ``blocked`` result of a task whose inputs are missing or empty: nothing ran, nothing was written."""
    reason = "missing input: " + "; ".join(p.message for p in problems)
    error_class = problems[0].error_class if len({p.error_class for p in problems}) == 1 else MISSING_INPUT
    error = {"class": error_class, "code": error_class, "message": reason, "type": "InputGuard"}
    return TaskResult(entry.task_id, BLOCKED, reason, 0, error, seconds=seconds)


def _plain(value: object) -> object:
    """Return ``value`` as JSON would carry it, so a plan read from a file compares equal."""
    return json.loads(json.dumps(value, sort_keys=True, default=str))


def _check_declaration(cls: type[Task], entry: PlanEntry) -> None:
    """Fail when the imported class declares other effects than the planned node (kind, options, sinks, sizes).

    Identity, outputs and reads are left out: the loader finds the class by name and the write guard
    refuses outputs outside the plan's targets. A period table's slice options are resolved by the plan.
    """
    declared = cls.declaration
    options = dict(declared.options)
    planned = [dict(t.options) for t in entry.targets[: len(declared.outputs)]]
    if isinstance(options.pop("period", None), dict):
        options.pop("partitions", None)
        for item in planned:
            item.pop("partitions", None)
    operations = tuple(sorted(declared.operations)) or (str(options.get("write") or DEFAULT_OPERATION),)
    found = {
        "kind": (declared.kind, entry.kind),
        "options": ([options] * len(planned), planned),
        "operations": ([operations] * len(planned), [t.operations for t in entry.targets[: len(planned)]]),
        "protected": ([declared.protected] * len(planned), [t.protected for t in entry.targets[: len(planned)]]),
        "external_sinks": (sorted(declared.external_sinks), entry.sinks),
        "ops": (declared.ops, entry.ops),
        "slice_mode": (declared.slice_mode, entry.slice_mode),
    }
    drift = [name for name, (now, then) in found.items() if _plain(now) != _plain(then)]
    if drift:
        msg = (
            f"{entry.task_id}: the imported class {entry.cls} declares other {', '.join(drift)} than the plan; "
            "plan again from the current source"
        )
        raise ValidationError(msg)


def _engines(choices: list[EngineChoice]) -> tuple[dict[str, object], ...]:
    """Return the feature engine choices a task recorded, serializable."""
    return tuple(c.to_dict() for c in choices)


def _coverage(entry: PlanEntry, execution: ExecutionContext) -> dict[str, str]:
    """Return the period key and the slice a write of ``entry`` covers, each only when set (a full write: none)."""
    facts = {"period": entry.period.key} if entry.period is not None else {}
    chosen = execution.slice if entry.slice_mode in ("", SLICEABLE) else None
    if chosen is not None and not chosen.everything:
        facts["slice"] = f"{chosen.dimension}={chosen.label()}"
    return facts


def _targets(entry: PlanEntry) -> tuple[str, ...]:
    return tuple(t.physical for t in entry.targets)


def _emit_finished(events: RunEvents | None, entry: PlanEntry, result: TaskResult) -> None:
    """Emit ``task_finished`` for a result, with its classified error and the upstream that blocked it."""
    if events is None:
        return
    fields: dict[str, object] = {"blocked_by": list(result.blocked_by), "reason": result.reason}
    if result.stability:
        fields["stability"] = [dict(s) for s in result.stability]
    if result.model_monitoring:
        fields["model_monitoring"] = [dict(m) for m in result.model_monitoring]
    if result.spark:
        fields["spark"] = dict(result.spark)
    events.emit(
        TASK_FINISHED,
        task_id=result.task_id,
        attempt=result.attempts,
        targets=_targets(entry),
        seconds=result.seconds,
        state=result.state,
        error=result.error,
        fields=fields,
    )


def _block(pending: list[PlanEntry], results: dict[str, TaskResult]) -> None:
    """Move pending entries whose dependency did not succeed to ``blocked`` (plan order covers chains)."""
    for entry in list(pending):
        bad = tuple(d for d in entry.depends_on if d in results and results[d].state in (FAILED, BLOCKED, NOT_RUN))
        if bad:
            results[entry.task_id] = TaskResult(entry.task_id, BLOCKED, "dependency did not succeed", blocked_by=bad)
            pending.remove(entry)


def _ready(entry: PlanEntry, results: dict[str, TaskResult], in_plan: set[str]) -> bool:
    ok = (SUCCEEDED, SKIPPED)
    return all(d not in in_plan or (d in results and results[d].state in ok) for d in entry.depends_on)


def run_plan(  # noqa: PLR0913 - one keyword per documented run setting
    plan: Plan,
    *,
    project_root: Path | str,
    execution: ExecutionContext,
    table_io: TableIO,
    concurrency: int | None = None,
    retry: RetryPolicy | None = None,
    dry_run: bool = False,
    fail_fast: bool = False,
    loader: Loader = load_task_class,
    sleep: Callable[[float], None] = time.sleep,
    externals: ExternalProvider | None = None,
    events: EventSink | RunEvents | None = None,
    run_id: str | None = None,
    notifier: AlertNotifier | None = None,
    notify: object = None,
    reprocess: Sequence[str] = (),
    input_inspector: InputInspector | None = None,
    revision: str | None = None,
    durations: Mapping[str, float] | None = None,
    max_weight: int | None = None,
    spark_metrics: SparkMetrics | None = None,
    origin_lookup: PrincipalLookup | None = None,
    ceiling: float | None = None,
    clock: Callable[[], float] = time.monotonic,
    milestones: MilestoneGate | None = None,
    cost_ceiling: float | None = None,
    measured_cost: Callable[[], float] | None = None,
) -> RunReport:
    """Execute a plan that passed :func:`validate_plan`; it is re-checked here for errors and grants.

    Entries run in plan order with at most ``concurrency`` threads (default: the context's). A failed
    task blocks every dependent, transitively; independent branches keep running unless ``fail_fast``
    stops new work (remaining tasks become ``not-run``). With ``dry_run`` no module is imported, no task
    is called and nothing is written: run entries are ``not-run`` and list their declared effects.

    With an ``events`` sink the run emits structured events (``run_started``, ``task_started``,
    ``task_retry``, ``task_finished``, ``run_finished``; see :mod:`bricksmith.ops`); the sink never
    changes the report, and its failures never fail the run. A :class:`~bricksmith.ops.events.RunEvents` made for this
    plan is used as it is, with its run id when ``run_id`` is not given
    (:func:`~bricksmith.ops.events.events_of_run`).

    With a ``notifier`` the stability alerts that open, escalate or recur are delivered through it after the task's
    rows are stored. ``notify`` is the project default policy (``True``, ``False`` or ``{on, min_severity}``) for
    tasks whose ``stability`` declaration has no ``notify`` of its own; without it only declared tasks notify.
    Delivery never fails a task and never changes the report.

    ``reprocess`` lists the periods (or ``first..last`` ranges) the run rewrites: every task that declares
    ``stability`` re-profiles those it has, so a backfill is judged again without raising ``refresh_periods``.

    With an ``input_inspector`` each task's declared data inputs are inspected before it runs; one that is missing,
    or empty for the period its producer writes, ends the task ``blocked`` (class ``missing_input``) with nothing
    written (a task opts out with ``require_inputs = False``, an input with ``optional_inputs``). Without one nothing
    is inspected.

    Every table write records its task id, this run's id, the plan fingerprint and the code ``revision`` (default: the
    Git commit of ``project_root``, ``unknown`` without one) in the Delta commit ``userMetadata`` and the table's
    ``bricksmith.last_write.*`` properties. When ``execution.bundle_target`` is the project's ``[sandbox]`` target,
    every table and view write also carries the run's owner tag (owner, change, expiry; see :mod:`bricksmith.sandbox`)
    in ``bricksmith.sandbox.*`` properties and beside the provenance in ``userMetadata``; such a run needs an owner
    (``BRICKSMITH_USER``) and is refused before it starts without one.

    With ``durations`` (estimated seconds per task id, e.g. :func:`bricksmith.runner.schedule.durations_from_runs`
    over the run log) ready entries start in order of longest remaining path, ties in plan order; without, in plan
    order. With ``max_weight`` the total ``weight`` of the running tasks (each task's ``ops`` weight, default 1)
    stays within it; a task heavier than the limit runs alone.

    When ``execution.bundle_target`` is a protected target of the project (see :mod:`bricksmith.protection`), a real
    run starts only if the caller's workspace principal is a declared origin; ``origin_lookup`` replaces the workspace
    lookup (tests, custom authentication). A dry run never looks anyone up.

    With ``spark_metrics`` (:class:`bricksmith.runner.metrics.SparkMetrics`) each task run gets a Spark job group of
    its own and its result, report entry and ``task_finished`` event carry one ``spark`` row of resource metrics
    (CPU time, I/O, shuffle and spill bytes, job and stage counts); without it nothing is collected.

    With a ``ceiling`` (seconds, e.g. a load sheet's) no task starts once that much time has passed on ``clock`` since
    the run began: the tasks still pending end ``not-run`` with the reason ``ceiling of N s reached``. A running task
    is not interrupted.

    With a ``cost_ceiling`` (the ``[ops.budgets] max_run_cost`` of the project, in the list-price currency) and a
    ``measured_cost`` (the run's cost so far, supplied by the caller) no task starts once the measured cost exceeds the
    ceiling: the tasks still pending end ``not-run`` with the reason ``cost ceiling of N reached``, and the
    ``run_cost_ceiling`` alert of :func:`bricksmith.ops.run_cost.check_run_cost` is delivered through ``notifier`` when
    one is set. A running task is not interrupted. A cost ceiling without a measure is refused.

    With ``milestones`` (:class:`bricksmith.runner.milestones.MilestoneGate`) a real run starts only when every
    required milestone stands for the gate's period; otherwise
    :class:`~bricksmith.runner.milestones.MilestonesMissingError` names the missing ones and no task runs. A dry run is
    not gated: it writes nothing.
    """
    if plan.errors:
        msg = "the plan has errors and cannot start: " + "; ".join(f"{i.code}: {i.message}" for i in plan.errors)
        raise PlanError(msg)
    check_authorization(plan)
    limit = concurrency or execution.concurrency
    _check_limits(limit, max_weight, ceiling)
    check_cost_limits(cost_ceiling, measured_cost)
    if milestones is not None and not dry_run:
        milestones.require()
    commit, tag = ("", None) if dry_run else _origin(project_root, execution, revision, origin_lookup)
    stream = events_of_run(events, plan.fingerprint, run_id=run_id, environment=execution.environment)
    if stream:
        stream.emit(RUN_STARTED, fields={
            "concurrency": limit, "dry_run": dry_run, "tasks": len(plan.entries), "process": process_identity(),
        })  # fmt: skip
    results: dict[str, TaskResult] = {}
    pending = [e for e in plan.entries if e.action == RUN]
    for entry in plan.entries:
        if entry.action != RUN:
            results[entry.task_id] = TaskResult(entry.task_id, SKIPPED, entry.reason)
    if dry_run:
        for entry in pending:
            effects = tuple((t.physical, op) for t in entry.targets for op in t.operations)
            results[entry.task_id] = TaskResult(entry.task_id, NOT_RUN, "dry run", writes=effects)
        return _finish(plan, results, stream, dry_run=True, limit=limit)

    weights = {e.task_id: weight_of(e) for e in pending}
    schedule = _Schedule(
        limit, max_weight, weights, remaining_paths(pending, durations) if durations is not None else None,
        {e.task_id: i for i, e in enumerate(plan.entries)},
        clock() + ceiling if ceiling is not None else None, clock, cost_ceiling, measured_cost, ceiling,
    )  # fmt: skip
    worker = _Worker(
        Path(project_root), execution, table_io, _granted(plan), retry or RetryPolicy(), loader, sleep, externals,
        stream, stream.run_id if stream else run_id or uuid.uuid4().hex, notifier, _policy(notify), tuple(reprocess),
        input_inspector=input_inspector, slices=period_slices(plan.entries),
        plan_fingerprint=plan.fingerprint, revision=commit, sandbox=tag.to_dict() if tag is not None else None,
        spark_metrics=spark_metrics,
    )  # fmt: skip
    why = _drive(worker, pending, results, {e.task_id for e in plan.entries}, schedule, fail_fast=fail_fast)
    for entry in pending:
        results[entry.task_id] = TaskResult(entry.task_id, NOT_RUN, why)
    return _finish(plan, results, stream, dry_run=False, limit=limit)


def task_worker(  # noqa: PLR0913 - the per-task settings of run_plan
    plan: Plan,
    *,
    project_root: Path | str,
    execution: ExecutionContext,
    table_io: TableIO,
    run_id: str,
    retry: RetryPolicy | None = None,
    loader: Loader = load_task_class,
    sleep: Callable[[float], None] = time.sleep,
    externals: ExternalProvider | None = None,
    events: EventSink | RunEvents | None = None,
    input_inspector: InputInspector | None = None,
    revision: str | None = None,
    origin_lookup: PrincipalLookup | None = None,
) -> Callable[[PlanEntry], TaskResult]:
    """Return the callable that runs one entry of ``plan`` exactly as :func:`run_plan` does (retries, guards, events).

    It is checked like :func:`run_plan` (no plan errors, grants authorized, a sandbox run has an owner). Every result
    carries ``run_id``; with ``events`` each call emits that task's ``task_started``/``task_finished`` events.
    ``events`` is a sink, or a :class:`~bricksmith.ops.events.RunEvents` made for this run and plan
    (:func:`~bricksmith.ops.events.events_of_run`).
    """
    if plan.errors:
        msg = "the plan has errors and cannot start: " + "; ".join(f"{i.code}: {i.message}" for i in plan.errors)
        raise PlanError(msg)
    check_authorization(plan)
    commit, tag = _origin(project_root, execution, revision, origin_lookup)
    stream = events_of_run(events, plan.fingerprint, run_id=run_id, environment=execution.environment)
    return _Worker(
        Path(project_root), execution, table_io, _granted(plan), retry or RetryPolicy(), loader, sleep, externals,
        stream, run_id, input_inspector=input_inspector, slices=period_slices(plan.entries),
        plan_fingerprint=plan.fingerprint, revision=commit, sandbox=tag.to_dict() if tag is not None else None,
    )  # fmt: skip


def _check_limits(limit: int, max_weight: int | None, ceiling: float | None) -> None:
    """Refuse a concurrency or weight limit below 1 and a ceiling that is not positive."""
    if limit < 1:
        msg = "concurrency must be at least 1"
        raise ValidationError(msg)
    if max_weight is not None and max_weight < 1:
        msg = "max_weight must be at least 1"
        raise ValidationError(msg)
    if ceiling is not None and ceiling <= 0:
        msg = f"ceiling must be positive, got {ceiling}"
        raise ValidationError(msg)


def check_cost_limits(cost_ceiling: float | None, measured_cost: Callable[[], float] | None) -> None:
    """Refuse a ceiling that is not positive (NaN included), and one with nothing to measure the run's cost against."""
    if cost_ceiling is None:
        return
    if not cost_ceiling > 0:
        msg = f"cost_ceiling must be positive, got {cost_ceiling}"
        raise ValidationError(msg)
    if measured_cost is None:
        msg = "cost_ceiling needs measured_cost: a ceiling with nothing to measure protects nothing"
        raise ValidationError(msg)


def _granted(plan: Plan) -> frozenset[tuple[str, str]]:
    return frozenset((g.object, op) for g in plan.grants for op in g.operations)


def _origin(
    project_root: Path | str,
    execution: ExecutionContext,
    revision: str | None,
    origin_lookup: PrincipalLookup | None = None,
) -> tuple[str, SandboxTag | None]:
    """Return the code revision of a real run and its sandbox owner tag.

    The run is refused before it starts when it targets a protected target from an undeclared origin, or a sandbox
    without an owner.
    """
    from bricksmith.compute_policy import check_compute  # noqa: PLC0415 - reads bricksmith.toml only for a real run
    from bricksmith.protection import require_origin  # noqa: PLC0415 - reads bricksmith.toml only for a real run
    from bricksmith.sandbox.tag import sandbox_tag  # noqa: PLC0415 - reads bricksmith.toml only for a real run

    require_origin(project_root, execution, "write", lookup=origin_lookup)
    check_compute(project_root, execution, lookup=origin_lookup)

    commit = revision if revision is not None else code_revision(str(project_root))
    return commit, sandbox_tag(project_root, execution, revision=commit)


def _policy(notify: object) -> NotifyPolicy | None:
    from bricksmith.monitor.stability.config import parse_notify  # noqa: PLC0415 - only with a project default

    return None if notify is None else parse_notify(notify)


def _finish(
    plan: Plan, results: dict[str, TaskResult], stream: RunEvents | None, *, dry_run: bool, limit: int
) -> RunReport:
    """Build the report and emit the events of the tasks that never reached a worker, then ``run_finished``."""
    report = _report(plan, results, dry_run=dry_run, limit=limit)
    if stream:
        for entry, result in zip(plan.entries, report.results, strict=True):
            if result.state in (SKIPPED, BLOCKED, NOT_RUN):
                _emit_finished(stream, entry, result)
        counts = report.to_dict()["counts"]
        stream.emit(RUN_FINISHED, state="succeeded" if report.ok else "failed", fields={"counts": counts})
    return report


def _report(plan: Plan, results: dict[str, TaskResult], *, dry_run: bool, limit: int) -> RunReport:
    ordered = tuple(
        replace(results[e.task_id], period=e.period.key) if e.period else results[e.task_id] for e in plan.entries
    )
    return RunReport(plan.fingerprint, dry_run, limit, ordered)


def apply_plan(
    plan: Plan,
    graph: TaskGraph,
    *,
    project_root: Path | str,
    execution: ExecutionContext,
    table_io: TableIO,
    **options: object,
) -> RunReport:
    """Validate ``plan`` against the current ``graph`` (stale, scope, grants) and run it.

    ``options`` are the keyword settings of :func:`run_plan`.
    """
    validate_plan(plan, graph)
    return run_plan(plan, project_root=project_root, execution=execution, table_io=table_io, **options)  # type: ignore[arg-type]


@dataclass(frozen=True)
class _Schedule:
    """The limits and the order ready entries start in (see :mod:`bricksmith.runner.schedule`)."""

    limit: int
    max_weight: int | None
    weights: Mapping[str, int]
    priority: Mapping[str, float] | None
    order: Mapping[str, int]
    deadline: float | None = None
    clock: Callable[[], float] = time.monotonic
    cost_ceiling: float | None = None
    measured_cost: Callable[[], float] | None = None
    ceiling: float | None = None

    def stop_reason(self, worker: _Worker) -> str | None:
        """Return why no new task may start (the time or the cost ceiling), or ``None``; deliver a cost alert."""
        if self.deadline is not None and self.clock() >= self.deadline:
            return f"ceiling of {self.ceiling:g} s reached"
        if self.cost_ceiling is None or self.measured_cost is None:
            return None
        return cost_stop_reason(self.cost_ceiling, self.measured_cost, run_id=worker.run_id, notifier=worker.notifier)


def cost_stop_reason(
    cost_ceiling: float, measured_cost: Callable[[], float], *, run_id: str, notifier: AlertNotifier | None
) -> str | None:
    """Return ``cost ceiling of N reached`` once the measured cost exceeds the ceiling, else ``None``.

    The ``run_cost_ceiling`` alert of :func:`bricksmith.ops.run_cost.check_run_cost` is delivered through ``notifier``
    when one is set. A NaN ceiling or measure fails closed: the run stops, as nothing can be compared.
    The run loop and the queue worker share this check, so "exceeds" has one definition.
    """
    from bricksmith.ops.budgets import Budgets  # noqa: PLC0415 - only for a run with a cost ceiling
    from bricksmith.ops.run_cost import RUN_COST_CEILING, check_run_cost  # noqa: PLC0415 - same

    measured = measured_cost()
    if math.isnan(cost_ceiling) or math.isnan(measured):
        return f"cost ceiling of {cost_ceiling:g} not enforceable: the ceiling or the measured cost is not a number"
    alerts = check_run_cost(measured, Budgets(max_run_cost=cost_ceiling), run_id=run_id)
    reached = [a for a in alerts if a.kind == RUN_COST_CEILING]
    if not reached:
        return None
    if notifier is not None:
        for alert in reached:
            notifier.notify(alert)
    return f"cost ceiling of {cost_ceiling:g} reached"


def _drive(  # noqa: PLR0913 - the scheduler's whole state
    worker: _Worker,
    pending: list[PlanEntry],
    results: dict[str, TaskResult],
    in_plan: set[str],
    schedule: _Schedule,
    *,
    fail_fast: bool,
) -> str:
    """Submit the ready entries :func:`~bricksmith.runner.schedule.pick` chooses, until nothing can start.

    Return the reason the entries left pending did not run: a ceiling the schedule reached, else a failure.
    """
    running: dict[Future[TaskResult], str] = {}
    stop = False
    reached: str | None = None
    with ThreadPoolExecutor(max_workers=schedule.limit, thread_name_prefix="bricksmith-task") as pool:
        while pending or running:
            _block(pending, results)
            if not stop and (reached := schedule.stop_reason(worker)) is not None:
                stop = True
            ready = [] if stop else [e for e in pending if _ready(e, results, in_plan)]
            chosen = pick(
                ready, running=len(running), running_weight=sum(schedule.weights[t] for t in running.values()),
                limit=schedule.limit, max_weight=schedule.max_weight, priority=schedule.priority,
                order=schedule.order,
            )  # fmt: skip
            for entry in chosen:
                pending.remove(entry)
                running[pool.submit(worker, entry)] = entry.task_id
            if not running:
                break
            finished, _ = wait(running, return_when=FIRST_COMPLETED)
            for future in finished:
                del running[future]
                result = future.result()
                results[result.task_id] = result
                stop = stop or (fail_fast and result.state == FAILED)
    return reached or "run stopped after a failure"
