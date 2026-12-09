"""Deployment units: which unit owns each resource, decided deterministically, and one unit's slice of the set.

A project that declares no ``[units]`` keeps one bundle and nothing here runs. With units, every task
belongs to exactly one unit (its ``select``); a job goes where most of its tasks live; a schema follows
the tasks of its scope, a volume its schema and a catalog the tasks of its schemas. A declared ``owns`` override wins
over the rule and carries its justification; anything with no basis (a Genie space, a hand-written
``preserved`` entry, a scope without tasks) needs one.
"""

from __future__ import annotations

import heapq
from collections import Counter
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING

from bricksmith.dab.jobs import PROJECT_ROOT_REF, Findings, _flatten, _matches, job_members
from bricksmith.dab.model import KIND_BRICKSMITH, KIND_RUN_JOB
from bricksmith.dab.spec import load_settings
from bricksmith.errors import ValidationError
from bricksmith.tasks.project import PROJECT_FILE

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping

    from bricksmith.dab.jobs import JobEdge
    from bricksmith.dab.model import JobResource, JobTask, ResourceSet
    from bricksmith.dab.spec import ArtifactSpec, BundleSettings, UnitSpec
    from bricksmith.graph.model import TaskGraph


@dataclass(frozen=True)
class Owner:
    """The unit that owns a resource and why."""

    unit: str
    reason: str

    def to_dict(self) -> dict[str, str]:
        """Return the machine-readable form."""
        return {"reason": self.reason, "unit": self.unit}


def _addresses(resources: ResourceSet) -> dict[str, str]:
    """Map every deployable address of the set to its type; referenced (unmanaged) entries deploy nothing."""
    found: dict[str, str] = {}
    for kind, items in (
        ("catalogs", resources.catalogs),
        ("schemas", resources.schemas),
        ("volumes", resources.volumes),
    ):
        for item in items:
            if item.managed:
                found[f"{kind}.{item.key}"] = kind
    for kind, items in (("jobs", resources.jobs), ("genie_spaces", resources.genie_spaces)):
        for item in items:
            found[f"{kind}.{item.key}"] = kind
    for entry in resources.preserved:
        found[entry] = "preserved"
    return found


def _majority(votes: Iterable[str]) -> tuple[str, int, int] | None:
    """Return the unit with strictly the most votes, its count and the total; ``None`` on a tie or no vote."""
    counts = Counter(votes)
    ranked = counts.most_common()
    if not ranked or (len(ranked) > 1 and ranked[0][1] == ranked[1][1]):
        return None
    return ranked[0][0], ranked[0][1], sum(counts.values())


class _Assigner:
    def __init__(self, units: tuple[UnitSpec, ...], addresses: Mapping[str, str], findings: Findings) -> None:
        self.findings = findings
        self.owners: dict[str, Owner] = {}
        claimed: dict[str, str] = {}
        for unit in units:
            for address, reason in unit.owns.items():
                if address not in addresses:
                    message = f"unit {unit.name} owns {address}, which is no deployable resource"
                    findings.error("unknown_override", address, message)
                elif address in claimed:
                    message = f"units {claimed[address]} and {unit.name} both declare owning {address}"
                    findings.error("unit_overlap", address, message)
                else:
                    claimed[address] = unit.name
                    self.owners[address] = Owner(unit.name, f"override: {reason}")

    def vote(self, address: str, votes: Iterable[str], what: str) -> None:
        if address in self.owners:
            return
        votes = list(votes)
        if not votes:
            self.findings.error("unowned_resource", address, f"no unit owns {address}; {what}; declare it in owns")
            return
        winner = _majority(votes)
        if winner is None:
            tied = ", ".join(sorted(set(votes)))
            message = f"units {tied} hold as many {what} of {address}; declare its owner in owns"
            self.findings.error("ambiguous_owner", address, message)
            return
        unit, count, total = winner
        self.owners[address] = Owner(unit, f"{count} of {total} {what}")

    def follow(self, address: str, parent: str, votes: Iterable[str], what: str) -> None:
        """Take the owner of ``parent`` when it has one, else decide by ``votes`` like :meth:`vote`."""
        if address in self.owners:
            return
        owner = self.owners.get(parent)
        if owner is None:
            self.vote(address, votes, what)
            return
        self.owners[address] = Owner(owner.unit, f"follows {parent}")


def task_units(graph: TaskGraph, settings: BundleSettings) -> dict[str, str]:
    """Return the unit of every task exactly one unit selects; a task with no unit or several is left out."""
    return _task_units(graph, settings.units, Findings())


def _task_units(graph: TaskGraph, units: tuple[UnitSpec, ...], findings: Findings) -> dict[str, str]:
    owners: dict[str, str] = {}
    for node in graph.tasks:
        matched = [unit.name for unit in units if _matches(node.id, unit.select)]
        if not matched:
            findings.error("unowned_task", node.id, "no unit selects this task")
        elif len(matched) > 1:
            findings.error("unit_overlap", node.id, f"task is selected by units {', '.join(matched)}")
        else:
            owners[node.id] = matched[0]
    return owners


def job_units(graph: TaskGraph, settings: BundleSettings) -> dict[str, str]:
    """Return the unit of every job the ownership rules place, before the jobs are assembled.

    The rules are :func:`assign`'s for jobs: a ``jobs.<key>`` override (the first unit declaring it), else
    the unit holding strictly most of the job's selected tasks. A tie or a job with no task is left out;
    :func:`assign` reports it.
    """
    if not settings.units:
        return {}
    tasks = _task_units(graph, settings.units, Findings())
    overrides: dict[str, str] = {}
    for unit in settings.units:
        for address in unit.owns:
            overrides.setdefault(address, unit.name)
    placed: dict[str, str] = {}
    for key, members in job_members(graph, settings.jobs).items():
        winner = _majority(tasks[t] for t in members if t in tasks)
        unit = overrides.get(f"jobs.{key}") or (winner[0] if winner else None)
        if unit:
            placed[key] = unit
    return placed


def assign(graph: TaskGraph, settings: BundleSettings, resources: ResourceSet, findings: Findings) -> dict[str, Owner]:
    """Return the owner of every deployable address of ``resources`` (the unfiltered set).

    Problems go to ``findings``. Referenced (unmanaged) catalogs, schemas and volumes deploy nothing
    and have no owner. Without declared units the result is empty: the project is one bundle.
    """
    if not settings.units:
        return {}
    tasks = _task_units(graph, settings.units, findings)
    assigner = _Assigner(settings.units, _addresses(resources), findings)

    def in_scopes(scopes: set[str]) -> list[str]:
        return [tasks[node.id] for node in graph.tasks if node.scope in scopes and node.id in tasks]

    members = job_members(graph, settings.jobs)
    for job in resources.jobs:
        assigner.vote(f"jobs.{job.key}", (tasks[t] for t in members.get(job.key, ()) if t in tasks), "tasks")
    _structure(assigner, resources, in_scopes)
    for space in resources.genie_spaces:
        assigner.vote(f"genie_spaces.{space.key}", (), "a Genie space has no tasks")
    for entry in resources.preserved:
        assigner.vote(entry, (), "a preserved resource is hand-written")
    return dict(sorted(assigner.owners.items()))


def _structure(assigner: _Assigner, resources: ResourceSet, in_scopes: Callable[[set[str]], list[str]]) -> None:
    """Own managed schemas by their tasks, volumes by their schema and catalogs by the tasks of their schemas."""
    for schema in resources.schemas:
        if schema.managed:
            assigner.vote(f"schemas.{schema.key}", in_scopes({schema.scope}), "tasks")
    by_scope = {schema.scope: f"schemas.{schema.key}" for schema in resources.schemas}
    for volume in resources.volumes:
        if volume.managed:
            parent = by_scope.get(volume.schema_scope, f"schemas.{volume.schema_scope}")
            assigner.follow(f"volumes.{volume.key}", parent, in_scopes({volume.schema_scope}), "tasks")
    for catalog in resources.catalogs:
        if catalog.managed:
            scopes = {s.scope for s in resources.schemas if s.catalog == catalog.name}
            assigner.vote(f"catalogs.{catalog.key}", in_scopes(scopes), "tasks")


def unit_slice(
    resources: ResourceSet, owners: Mapping[str, Owner], unit: str, *, keep: Iterable[str] = ()
) -> ResourceSet:
    """Return the resources ``unit`` owns, plus the referenced (unmanaged) entries every unit may read.

    ``keep`` adds addresses another unit owns now: a unit migration still declares in its source unit what that
    unit unbinds, so the Databricks CLI can find it there.
    """
    kept = set(keep)

    def held(address: str) -> bool:
        owner = owners.get(address)
        return address in kept or (owner is not None and owner.unit == unit)

    def mine(kind: str, key: str) -> bool:
        return held(f"{kind}.{key}")

    return replace(
        resources,
        catalogs=tuple(c for c in resources.catalogs if not c.managed or mine("catalogs", c.key)),
        schemas=tuple(s for s in resources.schemas if not s.managed or mine("schemas", s.key)),
        volumes=tuple(v for v in resources.volumes if not v.managed or mine("volumes", v.key)),
        jobs=tuple(j for j in resources.jobs if mine("jobs", j.key)),
        genie_spaces=tuple(g for g in resources.genie_spaces if mine("genie_spaces", g.key)),
        preserved=tuple(p for p in resources.preserved if held(p)),
    )


@dataclass(frozen=True, order=True)
class UnitContract:
    """A contract between jobs of two units: ``consumer`` (in ``unit``) needs ``producer`` (in ``producer_unit``)."""

    unit: str
    producer_unit: str
    kind: str
    consumer: str
    producer: str

    def to_dict(self) -> dict[str, str]:
        """Return the machine-readable form."""
        return {
            "consumer": f"jobs.{self.consumer}",
            "kind": self.kind,
            "producer": f"jobs.{self.producer}",
            "producer_unit": self.producer_unit,
            "unit": self.unit,
        }


def unit_contracts(edges: Iterable[JobEdge], owners: Mapping[str, Owner]) -> tuple[UnitContract, ...]:
    """Return the cross-job contracts whose two jobs belong to different units, sorted."""
    found: set[UnitContract] = set()
    for edge in edges:
        mine, theirs = owners.get(f"jobs.{edge.consumer}"), owners.get(f"jobs.{edge.producer}")
        if mine and theirs and mine.unit != theirs.unit:
            found.add(UnitContract(mine.unit, theirs.unit, edge.kind, edge.consumer, edge.producer))
    return tuple(sorted(found))


def deploy_order(
    units: Iterable[str], contracts: Iterable[UnitContract], findings: Findings
) -> tuple[dict[str, tuple[str, ...]], tuple[str, ...]]:
    """Return the units each unit deploys after, and a deploy order; a cycle is a ``unit_cycle`` error.

    Only ``run_job`` contracts order units: the started job must exist for its id to resolve at deploy
    time. ``trigger`` and ``external`` contracts are met at run time and impose no order.
    """
    names = sorted(units)
    after = {name: {c.producer_unit for c in contracts if c.kind == "run_job" and c.unit == name} for name in names}
    waiting = {name: set(needs) for name, needs in after.items()}
    ready = [name for name, needs in waiting.items() if not needs]
    heapq.heapify(ready)
    order: list[str] = []
    while ready:
        current = heapq.heappop(ready)
        order.append(current)
        del waiting[current]
        for name, needs in waiting.items():
            if current in needs:
                needs.discard(current)
                if not needs:
                    heapq.heappush(ready, name)
    if waiting:
        findings.error("unit_cycle", min(waiting), f"units start each other's jobs: {_cycle(waiting, min(waiting))}")
    return {name: tuple(sorted(needs)) for name, needs in after.items()}, tuple(order)


def _cycle(after: Mapping[str, set[str]], start: str) -> str:
    """Return one cycle from ``start`` as ``a -> b -> a``; every unit in ``after`` still needs one of them."""
    path = [start]
    while True:
        current = min(after[path[-1]])
        if current in path:
            return " -> ".join([*path[path.index(current) :], current])
        path.append(current)


def started_jobs(resources: ResourceSet, jobs: Iterable[JobResource]) -> dict[str, str]:
    """Return the jobs a unit slice starts but does not hold, by key, with the name they deploy under."""
    held = {job.key for job in resources.jobs}
    names = {job.key: job.name for job in jobs}
    started = {
        task.job
        for job in resources.jobs
        for task in _flatten(job.tasks)
        if task.kind == KIND_RUN_JOB and task.job not in held and task.job in names
    }
    return {key: names[key] for key in sorted(started)}


#: How a bricksmith task names a project shipped inside an installed package (:mod:`bricksmith.runner.project_ref`).
PACKAGE_PREFIX = "package:"


def _runs_bricksmith(job: JobResource) -> bool:
    return any(task.kind == KIND_BRICKSMITH for task in _flatten(job.tasks))


def unpinned_units(
    settings: BundleSettings, jobs: Iterable[JobResource], owners: Mapping[str, Owner], findings: Findings
) -> None:
    """With a code artifact declared, report each unit that runs bricksmith tasks but pins no version."""
    if settings.artifact is None:
        return
    running = {owner.unit for job in jobs if _runs_bricksmith(job) and (owner := owners.get(f"jobs.{job.key}"))}
    for unit in settings.units:
        if unit.name in running and not unit.version:
            message = f"unit {unit.name} runs bricksmith tasks; pin the code artifact: version in [units.{unit.name}]"
            findings.error("unpinned_unit", unit.name, message)


def _project_argument(task: JobTask, reference: str) -> JobTask:
    inner = _project_argument(task.inner, reference) if task.inner is not None else None
    if task.kind != KIND_BRICKSMITH:
        return replace(task, inner=inner)
    parameters = tuple(reference if value == PROJECT_ROOT_REF else value for value in task.parameters)
    return replace(task, parameters=parameters, inner=inner)


def pin_artifact(resources: ResourceSet, settings: BundleSettings, unit: str) -> ResourceSet:
    """Point the jobs of ``unit``'s slice at the code artifact version the unit pins; unchanged without a pin.

    The ``[bundle] wheel`` dependency becomes the pinned artifact (added first to a job running bricksmith tasks
    that lacks it), and every bricksmith task loads the project from the artifact's installed package instead of
    the files synced to the unit's root.
    """
    spec = require_unit(settings, unit)
    artifact: ArtifactSpec | None = settings.artifact
    if spec is None or artifact is None or not spec.version:
        return resources
    pinned = artifact.reference(spec.version)
    reference = PACKAGE_PREFIX + artifact.package

    def pin(job: JobResource) -> JobResource:
        dependencies = [pinned if item == settings.wheel else item for item in job.environment.dependencies]
        if _runs_bricksmith(job) and pinned not in dependencies:
            dependencies.insert(0, pinned)
        environment = replace(job.environment, dependencies=tuple(dict.fromkeys(dependencies)))
        tasks = tuple(_project_argument(task, reference) for task in job.tasks)
        return replace(job, environment=environment, tasks=tasks)

    return replace(resources, jobs=tuple(pin(job) for job in resources.jobs))


def require_unit(settings: BundleSettings, unit: str | None) -> UnitSpec | None:
    """Return the declared unit named ``unit``; a name the project does not declare is a validation error."""
    if unit is None:
        return None
    for spec in settings.units:
        if spec.name == unit:
            return spec
    names = ", ".join(spec.name for spec in settings.units) or "none declared"
    msg = f"unknown deployment unit {unit!r} (units: {names})"
    raise ValidationError(msg)


def locate(bundle_root: Path | str) -> tuple[Path, str | None]:
    """Return the project root and the deployment unit for a bundle root (the Databricks CLI's working directory).

    A directory holding ``bricksmith.toml`` is the project itself (no unit). Otherwise the nearest
    parent holding one is the project when it declares a unit whose ``root`` is this directory; with
    no such unit the directory stays the project, as before units existed.
    """
    start = Path(bundle_root).resolve()
    if (start / PROJECT_FILE).is_file():
        return start, None
    for parent in start.parents:
        if (parent / PROJECT_FILE).is_file():
            for unit in load_settings(parent).units:
                if (parent / unit.root).resolve() == start:
                    return parent, unit.name
            break
    return start, None
