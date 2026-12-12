"""Job assembly and validation: graph tasks, workflow tasks included, become ordered, checked job tasks."""

from __future__ import annotations

import fnmatch
import hashlib
import heapq
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, cast

from bricksmith.dab.model import (
    KIND_BRICKSMITH,
    KIND_CONDITION,
    KIND_FOR_EACH,
    KIND_RUN_JOB,
    ClusterResource,
    Dependency,
    Environment,
    JobResource,
    JobTask,
    Notifications,
    RunIdentity,
    Schedule,
    TableTrigger,
)
from bricksmith.dab.spec import COMPUTE_SERVERLESS, ClusterSpec, JobSpec, checked_parameters
from bricksmith.errors import ValidationError
from bricksmith.tasks.diagnostics import ERROR, WARNING, Diagnostic
from bricksmith.tasks.workflow import JOB_FIELDS

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

    from bricksmith.dab.spec import BundleSettings
    from bricksmith.graph.model import TaskGraph, TaskNode

#: The wheel's console script that runs ``bricksmith.runner.entrypoint:main``, which raises ``SystemExit``
#: with the run's non-zero exit code so a failed run fails its job task.
ENTRY_POINT = "bricksmith-run"
PACKAGE = "bricksmith"
PROJECT_ROOT_REF = "${workspace.file_path}"
TARGET_REF = "${bundle.target}"
#: The job parameter that carries a run's ``--period`` to its bricksmith tasks; empty derives from today.
PERIOD_PARAMETER = "period"
PERIOD_REF = "{{job.parameters.period}}"
#: The job parameter a job declares to receive the periods to profile again (the monitoring app's reprocess starts
#: the job with it); each bricksmith task of that job passes it to the entrypoint as ``--reprocess``.
REPROCESS_PARAMETER = "reprocess"
REPROCESS_REF = "{{job.parameters.reprocess}}"
#: The run's start date (a Databricks dynamic value reference): every task of one run resolves periods from it.
TODAY_REF = "{{job.start_time.iso_date}}"
#: The first serverless environment version that runs JAR tasks and accepts ``java_dependencies``.
JAR_ENVIRONMENT_VERSION = 4
TRIGGER_CONDITIONS = ("ANY_UPDATED", "ALL_UPDATED")
OUTCOMES = ("true", "false")
_TASK_KEY = re.compile(r"[A-Za-z0-9_-]{1,100}")
_TABLE = re.compile(r"[^.\s]+\.[^.\s]+\.[^.\s]+")
_QUARTZ_FIELDS = (6, 7)
_TASK_KEY_LIMIT = 100


def task_key(task_id: str) -> str:
    """Return the job task key for a graph task id (stable; hashed when it has to be shortened)."""
    key = re.sub(r"[^A-Za-z0-9_-]+", "_", task_id).strip("_")
    if len(key) > _TASK_KEY_LIMIT:
        key = key[:90] + "_" + hashlib.sha256(task_id.encode()).hexdigest()[:8]
    return key


def literal_pattern(task_id: str) -> str:
    """Escape ``fnmatch`` metacharacters so a task id selects exactly itself."""
    return re.sub(r"([*?\[])", r"[\1]", task_id)


def _matches(task_id: str, patterns: Iterable[str]) -> bool:
    bare = task_id.split("[", 1)[0]
    return any(fnmatch.fnmatchcase(task_id, p) or fnmatch.fnmatchcase(bare, p) for p in patterns)


class Findings:
    """Collects diagnostics for one assembly."""

    def __init__(self) -> None:
        """Start empty."""
        self.items: list[Diagnostic] = []

    def error(self, code: str, subject: str, message: str) -> None:
        """Record an error."""
        self.items.append(Diagnostic(code, ERROR, subject, message))

    def warning(self, code: str, subject: str, message: str) -> None:
        """Record a warning."""
        self.items.append(Diagnostic(code, WARNING, subject, message))


@dataclass(frozen=True)
class JobEdge:
    """A cross-job contract: job ``consumer`` needs job ``producer`` through ``kind``.

    ``kind`` is ``run_job``, ``trigger`` or ``external``.
    """

    consumer: str
    producer: str
    kind: str


class _Selection:
    """The graph tasks each job runs, and which job owns each task."""

    def __init__(self, graph: TaskGraph, specs: tuple[JobSpec, ...], findings: Findings) -> None:
        self.members: dict[str, list[TaskNode]] = {}
        self.owner: dict[str, str] = {}
        enabled = [node for node in graph.tasks if node.enabled]
        for spec in specs:
            chosen: list[TaskNode] = []
            for pattern in spec.select:
                found = [node for node in enabled if _matches(node.id, [pattern])]
                if not found:
                    findings.error("unknown_task", spec.key, f"select pattern {pattern!r} matches no enabled task")
                chosen.extend(found)
            kept = [node for node in {n.id: n for n in chosen}.values() if not _matches(node.id, spec.exclude)]
            self.members[spec.key] = sorted(kept, key=lambda node: node.id)
            for node in kept:
                if node.id in self.owner:
                    message = f"task {node.id} is selected by jobs {self.owner[node.id]} and {spec.key}"
                    findings.error("duplicate_task", node.id, message + "; share it with a run_job contract instead")
                else:
                    self.owner[node.id] = spec.key


def job_members(graph: TaskGraph, specs: tuple[JobSpec, ...]) -> dict[str, tuple[str, ...]]:
    """Return each job's task ids as the bundle selects them: enabled tasks its patterns pick, minus exclusions."""
    selection = _Selection(graph, specs, Findings())
    return {key: tuple(node.id for node in nodes) for key, nodes in selection.members.items()}


def _contract_kind(value: str) -> tuple[str, str]:
    kind, _, argument = value.partition(":")
    return kind, argument


def _check_options(spec: JobSpec, settings: BundleSettings, findings: Findings) -> None:  # noqa: C901, PLR0912
    key = spec.key
    if settings.compute != COMPUTE_SERVERLESS:
        message = (
            f"compute {settings.compute!r} is not supported for the bundle; jobs run on serverless compute "
            "unless a job selects a [bundle.clusters.<name>] cluster"
        )
        findings.error("unsupported_compute", key, message)
    if spec.cluster and spec.cluster not in settings.clusters:
        known = ", ".join(sorted(settings.clusters)) or "none"
        findings.error(
            "unknown_cluster", key, f"cluster {spec.cluster!r} is not declared in [bundle.clusters] ({known})"
        )
    if not re.fullmatch(r"\d+", settings.environment_version):
        findings.error(
            "unsupported_option", key, f"environment_version {settings.environment_version!r} is not a number"
        )
    if spec.schedule and spec.trigger_tables:
        findings.error("incompatible_trigger", key, "a job has either a schedule or a table-update trigger, not both")
    if spec.schedule and len(spec.schedule.split()) not in _QUARTZ_FIELDS:
        findings.error("invalid_schedule", key, f"schedule {spec.schedule!r} must be a Quartz cron expression")
    if spec.trigger_tables:
        for table in spec.trigger_tables:
            if not _TABLE.fullmatch(table):
                findings.error("invalid_trigger", key, f"trigger table {table!r} must be catalog.schema.table")
        if spec.trigger_condition not in TRIGGER_CONDITIONS:
            findings.error("invalid_trigger", key, f"trigger_condition must be one of {', '.join(TRIGGER_CONDITIONS)}")
    if spec.run_as_user and spec.run_as_service_principal:
        findings.error("incompatible_identity", key, "run_as_user and run_as_service_principal are exclusive")
    if spec.max_concurrent_runs < 1:
        findings.error("invalid_limit", key, "max_concurrent_runs must be at least 1")
    for address in (*spec.notify_start, *spec.notify_success, *spec.notify_failure):
        if "@" not in address:
            findings.error("invalid_notification", key, f"notification recipient {address!r} is not an address")
    try:
        checked_parameters(spec)
    except ValidationError as error:
        findings.error("invalid_parameter", key, error.message)


class _Units:
    """The deployment unit of each job (empty without units) and the cross-job contracts found while assembling."""

    def __init__(self, unit_of_job: Mapping[str, str], edges: list[JobEdge]) -> None:
        self.unit_of_job = unit_of_job
        self.edges = edges

    def crossing(self, consumer: str, producer: str) -> tuple[str, str] | None:
        """Return the two units when both jobs have one and they differ."""
        mine, theirs = self.unit_of_job.get(consumer), self.unit_of_job.get(producer)
        return (mine, theirs) if mine and theirs and mine != theirs else None

    def record(self, consumer: str, producer: str, kind: str) -> None:
        edge = JobEdge(consumer, producer, kind)
        if edge not in self.edges:
            self.edges.append(edge)


class _JobBuilder:
    """Assembles and checks one job."""

    def __init__(  # noqa: PLR0913, PLR0917 - the collaborators of one assembly
        self,
        spec: JobSpec,
        graph: TaskGraph,
        selection: _Selection,
        specs: Mapping[str, JobSpec],
        settings: BundleSettings,
        findings: Findings,
        units: _Units,
    ) -> None:
        self.spec = spec
        self.graph = graph
        self.selection = selection
        self.specs = specs
        self.settings = settings
        self.findings = findings
        self.units = units
        self.inner = self.iterated(selection.members[spec.key])
        nested = {node.id for node in self.inner.values()}
        self.members = [node for node in selection.members[spec.key] if node.id not in nested]
        self.ids = {node.id for node in self.members}
        self.periodic = any(isinstance(node.metadata.get("period"), dict) for node in self.members)
        self.keys: dict[str, str] = {}
        self.deps: dict[str, list[Dependency]] = {}
        self.extra: dict[str, JobTask] = {}

    def iterated(self, members: list[TaskNode]) -> dict[str, TaskNode]:
        """Return, per selected for-each task, the workflow task its ``iterate`` class names."""
        inner: dict[str, TaskNode] = {}
        for node in members:
            if node.kind != KIND_FOR_EACH:
                continue
            name = node.metadata.get("iterate")
            found = [n for n in self.graph.tasks if n.path == node.path and n.cls == name]
            subject = f"{self.spec.key}:{node.id}"
            if len(found) != 1 or found[0].kind not in JOB_FIELDS or found[0].kind == KIND_FOR_EACH:
                message = f"iterate names {name!r}, which is not one workflow task class (not a ForEach) of {node.path}"
                self.findings.error("invalid_step", subject, message)
            elif found[0].after:
                message = (
                    f"the iterated task {found[0].id} runs inside the loop, so it cannot declare after "
                    f"({', '.join(found[0].after)}); declare after on the ForEach task"
                )
                self.findings.error("invalid_step", subject, message)
            else:
                inner[node.id] = found[0]
        return inner

    # -- keys ---------------------------------------------------------------------------------
    def assign_keys(self) -> None:
        taken: dict[str, str] = {}
        for node in (*self.members, *self.inner.values()):
            key = task_key(node.id)
            if not _TASK_KEY.fullmatch(key):
                self.findings.error("invalid_step", node.id, f"cannot derive a job task key from {node.id!r}")
            if key in taken:
                self.findings.error("key_collision", node.id, f"tasks {taken[key]} and {node.id} map to key {key!r}")
            taken[key] = node.id
            self.keys[node.id] = key

    def reference(self, node: TaskNode, item: str) -> Dependency | None:
        """Resolve one ``after`` entry: a task id, or a task name in the node's own schema."""
        subject = f"{self.spec.key}:{node.id}"
        name, _, outcome = item.partition(":")
        target = name if name in self.ids else f"{node.scope}.{name}"
        if target not in self.ids:
            self.findings.error("unknown_reference", subject, f"after names {name!r}, which is not a task of this job")
            return None
        if outcome and (outcome not in OUTCOMES or self.graph.task(target).kind != KIND_CONDITION):
            message = f"after {item!r}: only a Condition task has the outcomes {' and '.join(OUTCOMES)}"
            self.findings.error("invalid_step", subject, message)
            return None
        return Dependency(self.keys[target], outcome)

    def add_dep(self, key: str, dependency: Dependency | None) -> None:
        if dependency and dependency not in self.deps.setdefault(key, []):
            self.deps[key].append(dependency)

    # -- edges --------------------------------------------------------------------------------
    def contract_for(self, producer: str) -> str:
        contracts = self.spec.contracts
        return contracts.get(producer) or next((v for k, v in contracts.items() if _matches(producer, [k])), "")

    def link(self, node: TaskNode, producer_id: str) -> None:
        subject = f"{self.spec.key}:{node.id}"
        if producer_id in self.ids:
            self.add_dep(node.id, Dependency(self.keys[producer_id]))
            return
        producer = self.graph.task(producer_id)
        owner = self.selection.owner.get(producer_id)
        contract = self.contract_for(producer_id)
        if not producer.enabled:
            self.findings.error("disabled_producer", subject, f"{node.id} needs {producer_id}, which is disabled")
            return
        if not contract:
            if not producer.static:
                self.uncontracted(node, producer_id, owner, subject)
            return
        kind, argument = _contract_kind(contract)
        if kind == "run_job":
            self.run_job_contract(node, producer_id, owner, argument, subject)
        elif kind == "trigger":
            self.trigger_contract(producer_id, subject)
            if owner:
                self.units.record(self.spec.key, owner, "trigger")
        elif kind == "external":
            self.external_contract(producer_id, owner, subject)
        else:
            self.findings.error(
                "contract_invalid", subject, f"contract {contract!r} must be run_job:<job>, trigger or external"
            )

    def uncontracted(self, node: TaskNode, producer_id: str, owner: str | None, subject: str) -> None:
        """Report an edge to a producer outside the job that no contract covers."""
        if owner and (crossing := self.units.crossing(self.spec.key, owner)):
            message = (
                f"{node.id} (unit {crossing[0]}) reads {producer_id}, which runs in job {owner} of unit "
                f"{crossing[1]}; declare a run_job, trigger or external contract"
            )
            self.findings.error("cross_unit_edge", subject, message)
        elif owner:
            message = f"{node.id} reads {producer_id}, which runs in job {owner}; declare a run_job or trigger contract"
            self.findings.error("cross_job_edge", subject, message)
        else:
            message = (
                f"{node.id} needs {producer_id}, which no job selected; "
                "add it to the selection or declare an external contract"
            )
            self.findings.error("missing_producer", subject, message)

    def external_contract(self, producer_id: str, owner: str | None, subject: str) -> None:
        """Accept an external producer, or one in a job of another deployment unit (acknowledged as external)."""
        if not owner:
            return
        if self.units.crossing(self.spec.key, owner):
            self.units.record(self.spec.key, owner, "external")
            return
        message = f"{producer_id} runs in job {owner}; an external contract cannot cover another bricksmith job"
        self.findings.error("cross_job_edge", subject, message)

    def require_targets(self, target: JobSpec, subject: str) -> None:
        """Flag a run_job to a target-restricted job when this job (no targets means every target) deploys beyond it."""
        if target.targets and (not self.spec.targets or not set(self.spec.targets) <= set(target.targets)):
            self.findings.error(
                "target_mismatch", subject, f"job {target.key} is not deployed to every target of {self.spec.key}"
            )

    def run_job_contract(self, node: TaskNode, producer_id: str, owner: str | None, job: str, subject: str) -> None:
        target = self.specs.get(job)
        if target is None or job == self.spec.key:
            self.findings.error(
                "contract_invalid", subject, f"run_job contract names {job!r}, which is not another job"
            )
            return
        if owner != job:
            where = f"runs in job {owner}" if owner else "no job selected"
            message = f"run_job:{job} does not cover {producer_id}, which {where}"
            self.findings.error("contract_invalid", subject, message)
            return
        self.require_targets(target, subject)
        existing = next(
            (self.keys[n.id] for n in self.members if n.kind == KIND_RUN_JOB and n.metadata.get("job") == job), ""
        )
        step_key = existing or f"run_{job}"
        if not existing and step_key not in self.extra:
            self.extra[step_key] = JobTask(step_key, KIND_RUN_JOB, job=job)
        self.add_dep(node.id, Dependency(step_key))
        self.units.record(self.spec.key, job, "run_job")

    def trigger_tables(self) -> tuple[str, ...]:
        """Return the job's trigger tables as the target in force names them.

        A trigger table is a logical task output name; it resolves to that output's physical name. A name no task
        produces (an external table) is kept as written.
        """
        physical = {output.name.casefold(): output.physical for output in self.graph.outputs}
        return tuple(physical.get(table.casefold(), table) for table in self.spec.trigger_tables)

    def trigger_contract(self, producer_id: str, subject: str) -> None:
        produced = {output.physical.casefold() for output in self.graph.outputs if producer_id in output.producers}
        watched = {table.casefold() for table in self.trigger_tables()}
        if not produced & watched:
            listed = ", ".join(sorted(produced)) or "none"
            message = f"trigger contract for {producer_id} needs a trigger table among its outputs ({listed})"
            self.findings.error("contract_invalid", subject, message)

    # -- assembly -----------------------------------------------------------------------------
    def check_contracts(self) -> None:
        for producer_id, contract in self.spec.contracts.items():
            if producer_id in self.ids:
                self.findings.warning("contract_unused", self.spec.key, f"contract for {producer_id} is inside the job")
            elif not any(n.id == producer_id or _matches(n.id, [producer_id]) for n in self.graph.tasks):
                message = f"contract names unknown task {producer_id!r} ({contract})"
                self.findings.error("contract_invalid", self.spec.key, message)

    def tasks(self) -> tuple[JobTask, ...]:
        for node in self.members:
            for producer_id in self.graph.dependencies(node.id):
                self.link(node, producer_id)
            for item in node.after:
                self.add_dep(node.id, self.reference(node, item))
        self.check_contracts()
        built = {
            self.keys[node.id]: self.workflow_task(node) if node.kind in JOB_FIELDS else self.bricksmith_task(node)
            for node in self.members
        }
        built.update(self.extra)
        return self.order(built)

    def bricksmith_task(self, node: TaskNode) -> JobTask:
        arguments = ["--project", PROJECT_ROOT_REF, "--target", TARGET_REF]
        if self.spec.environment:
            arguments += ["--env", self.spec.environment]
        arguments += ["--task", literal_pattern(node.id), "--no-upstream", "--partial"]
        if self.periodic:
            arguments += ["--today", TODAY_REF, "--period", PERIOD_REF]
        if REPROCESS_PARAMETER in self.spec.parameters:
            arguments += ["--reprocess", REPROCESS_REF]
        return JobTask(
            key=self.keys[node.id],
            kind=KIND_BRICKSMITH,
            task_id=node.id,
            depends_on=tuple(self.deps.get(node.id, ())),
            parameters=tuple(arguments),
            max_retries=self.spec.max_retries,
        )

    def workflow_task(self, node: TaskNode) -> JobTask:
        """Return the job task of a workflow task: the payload its base translated, plus its ordering."""
        options = node.metadata
        job = str(options.get("job", ""))
        if node.kind == KIND_RUN_JOB:
            subject = f"{self.spec.key}:{node.id}"
            if job not in self.specs:
                self.findings.error("invalid_step", subject, f"run_job task references unknown job {job!r}")
            elif job == self.spec.key:
                self.findings.error("job_cycle", subject, "a job cannot run itself")
            else:
                self.require_targets(self.specs[job], subject)
                self.units.record(self.spec.key, job, "run_job")
        inner = self.inner.get(node.id)
        return JobTask(
            key=self.keys[node.id],
            kind=node.kind,
            task_id=node.id,
            depends_on=tuple(self.deps.get(node.id, ())),
            payload=dict(cast("dict[str, Any]", options.get("task", {}))),
            job=job,
            inner=self.workflow_task(inner) if inner else None,
            timeout_seconds=cast("int", options.get("timeout_seconds", 0)),
            max_retries=cast("int", options.get("max_retries", 0)),
            libraries=tuple(cast("list[str]", options.get("libraries", ()))),
        )

    def order(self, built: dict[str, JobTask]) -> tuple[JobTask, ...]:
        """Return the tasks in a deterministic topological order; a cycle is an error."""
        waiting = {key: {d.key for d in task.depends_on if d.key in built} for key, task in built.items()}
        ready = [key for key, needs in waiting.items() if not needs]
        heapq.heapify(ready)
        ordered: list[JobTask] = []
        while ready:
            current = heapq.heappop(ready)
            ordered.append(built[current])
            del waiting[current]
            for key, needs in waiting.items():
                if current in needs:
                    needs.discard(current)
                    if not needs:
                        heapq.heappush(ready, key)
        if waiting:
            self.findings.error(
                "step_cycle", self.spec.key, f"tasks depend on each other: {', '.join(sorted(waiting))}"
            )
            ordered.extend(built[key] for key in sorted(waiting))
        return tuple(ordered)

    def resource(self, tasks: tuple[JobTask, ...]) -> JobResource:
        spec = self.spec
        notifications = Notifications(spec.notify_start, spec.notify_success, spec.notify_failure)
        has_notice = any((notifications.on_start, notifications.on_success, notifications.on_failure))
        try:
            parameters = checked_parameters(spec)
        except ValidationError:
            parameters = {}
        if self.periodic:
            parameters = {PERIOD_PARAMETER: "", **parameters}
        wheel = (self.settings.wheel,) if self.settings.wheel else ()
        flat = _flatten(tasks)
        cluster = self.settings.clusters.get(spec.cluster)
        python_libraries = _unique(lib for t in flat if t.kind == "python_wheel" for lib in t.libraries)
        java_libraries = _unique(lib for t in flat if t.kind == "spark_jar" for lib in t.libraries)
        return JobResource(
            key=spec.key,
            name=spec.name or spec.key,
            tasks=tasks,
            environment=Environment(
                self.settings.environment_version, _unique((*wheel, *python_libraries)), java_libraries
            ),
            schedule=Schedule(spec.schedule, spec.timezone, spec.paused) if spec.schedule else None,
            trigger=(
                TableTrigger(
                    tuple(sorted(self.trigger_tables())),
                    spec.trigger_condition,
                    spec.trigger_min_seconds,
                    spec.trigger_wait_seconds,
                    spec.paused,
                )
                if spec.trigger_tables
                else None
            ),
            notifications=notifications if has_notice else None,
            run_as=(
                RunIdentity(spec.run_as_user, spec.run_as_service_principal)
                if spec.run_as_user or spec.run_as_service_principal
                else None
            ),
            max_concurrent_runs=spec.max_concurrent_runs,
            timeout_seconds=spec.timeout_seconds,
            parameters=parameters,
            tags=dict(spec.tags),
            targets=spec.targets,
            cluster=_cluster_resource(cluster) if cluster else None,
            budget_policy_id=spec.budget_policy,
        )


def _cluster_resource(cluster: ClusterSpec) -> ClusterResource:
    """Return the resource of a declared cluster."""
    return ClusterResource(
        key=cluster.key,
        spark_version=cluster.spark_version,
        node_type_id=cluster.node_type_id,
        num_workers=cluster.num_workers,
        min_workers=cluster.min_workers,
        max_workers=cluster.max_workers,
        single_node=cluster.single_node,
        data_security_mode=cluster.data_security_mode,
        policy_id=cluster.policy_id,
        spark_conf=dict(cluster.spark_conf),
        custom_tags=dict(cluster.custom_tags),
        spot_executors=cluster.spot_executors,
    )


def _flatten(tasks: Iterable[JobTask]) -> list[JobTask]:
    """Return every task, the inner task of a for-each included."""
    flat: list[JobTask] = []
    for task in tasks:
        flat.append(task)
        if task.inner is not None:
            flat.extend(_flatten([task.inner]))
    return flat


def _unique(items: Iterable[str]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(items))


def _check_serverless_tasks(
    spec: JobSpec, tasks: tuple[JobTask, ...], settings: BundleSettings, findings: Findings
) -> None:
    """Refuse the task types serverless compute cannot run, and a JAR task on too old an environment.

    A job on a declared cluster runs on classic compute, where both restrictions are lifted.
    """
    if spec.cluster in settings.clusters:
        return
    flat = _flatten(tasks)
    for task in flat:
        if task.kind == "spark_submit":
            findings.error(
                "unsupported_serverless_task",
                f"{spec.key}:{task.task_id}",
                "SparkSubmit cannot run on serverless compute; use SparkJar or select a bundle cluster",
            )
    has_jar = any(t.kind == "spark_jar" for t in flat)
    if (
        has_jar
        and settings.environment_version.isdigit()
        and int(settings.environment_version) < JAR_ENVIRONMENT_VERSION
    ):
        findings.error(
            "unsupported_option",
            spec.key,
            f"SparkJar tasks need environment_version {JAR_ENVIRONMENT_VERSION} or later on serverless, "
            f"got {settings.environment_version!r}",
        )


def _job_cycles(specs: Mapping[str, JobSpec], jobs: list[JobResource], findings: Findings) -> None:
    edges = {job.key: {t.job for t in job.tasks if t.kind == KIND_RUN_JOB and t.job in specs} for job in jobs}
    state: dict[str, int] = {}

    def visit(key: str, path: tuple[str, ...]) -> None:
        if state.get(key) == 1:
            findings.error("job_cycle", key, f"jobs start each other: {' -> '.join((*path, key))}")
            return
        if state.get(key) == 2:  # noqa: PLR2004 - 1 visiting, 2 done
            return
        state[key] = 1
        for nxt in sorted(edges.get(key, ())):
            visit(nxt, (*path, key))
        state[key] = 2

    for key in sorted(edges):
        visit(key, ())


def assemble_jobs(  # noqa: PLR0913 - the unit map and the edge sink are keyword-only
    graph: TaskGraph,
    specs: tuple[JobSpec, ...],
    settings: BundleSettings,
    findings: Findings,
    *,
    unit_of_job: Mapping[str, str] | None = None,
    edges: list[JobEdge] | None = None,
) -> tuple[JobResource, ...]:
    """Assemble and validate every declared job; problems go to ``findings`` (nothing is raised).

    ``unit_of_job`` maps a job key to its deployment unit: an edge between jobs of different units is
    ``cross_unit_edge`` without a contract, and an ``external`` contract may cover it. Every cross-job
    contract is appended to ``edges``.
    """
    by_key = {spec.key: spec for spec in specs}
    units = _Units(unit_of_job or {}, edges if edges is not None else [])
    selection = _Selection(graph, specs, findings)
    jobs: list[JobResource] = []
    for spec in specs:
        _check_options(spec, settings, findings)
        builder = _JobBuilder(spec, graph, selection, by_key, settings, findings, units)
        builder.assign_keys()
        tasks = builder.tasks()
        if not tasks:
            findings.error("empty_job", spec.key, "the job selects no task")
        if any(t.kind == KIND_BRICKSMITH for t in tasks) and not settings.wheel and settings.artifact is None:
            findings.error(
                "missing_wheel",
                spec.key,
                "bricksmith tasks need [bundle] wheel or [bundle.artifact] (the wheel is the dependency)",
            )
        _check_serverless_tasks(spec, tasks, settings, findings)
        jobs.append(builder.resource(tasks))
    names: dict[str, str] = {}
    for job in jobs:
        if job.name in names:
            findings.error(
                "name_collision", job.key, f"jobs {names[job.name]} and {job.key} share the name {job.name!r}"
            )
        names[job.name] = job.key
    _job_cycles(by_key, jobs, findings)
    return tuple(jobs)
