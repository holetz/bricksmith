"""The thin adapter from the resource model to ``databricks-bundles`` objects.

``databricks-bundles`` (the ``bundle`` extra) is imported inside the functions that need it, so the
rest of :mod:`bricksmith.dab` works without it.
"""

from __future__ import annotations

import json
import os
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from bricksmith.dab.build import build_resources
from bricksmith.dab.jobs import ENTRY_POINT, PACKAGE
from bricksmith.dab.model import KIND_BRICKSMITH, KIND_FOR_EACH, KIND_RUN_JOB
from bricksmith.dab.spec import load_settings
from bricksmith.dab.units import locate, unit_slice
from bricksmith.errors import MissingExtraError, ValidationError
from bricksmith.tasks.project import PROJECT_FILE
from bricksmith.tasks.workflow import JOB_FIELDS

if TYPE_CHECKING:
    from collections.abc import Mapping

    from databricks.bundles.core import Bundle, Resources  # pyright: ignore[reportMissingImports]

    from bricksmith.dab.model import ClusterResource, GenieSpaceResource, JobResource, JobTask, ResourceSet

ENVIRONMENT_KEY = "bricksmith"
#: Kinds that run code in the job's serverless environment and so name it.
ENVIRONMENT_KINDS = frozenset({KIND_BRICKSMITH, "notebook", "python_script", "python_wheel", "spark_jar", "dbt"})
#: Kinds that run code on the job's classic cluster: the serverless kinds plus ``spark_submit``.
CLUSTER_KINDS = ENVIRONMENT_KINDS | {"spark_submit"}
#: The environment variable ``bricksmith bundle plan``/``apply`` set for the CLI: a JSON object mapping the name of
#: each job another deployment unit deploys, and this unit starts, to the id it resolved to at deploy time.
JOB_IDS_ENV = "BRICKSMITH_JOB_IDS"
#: The environment variable ``bricksmith bundle units migrate`` sets while it unbinds: a JSON list of the addresses
#: the source unit no longer owns but still declares, so the Databricks CLI can find what it unbinds.
UNIT_KEEP_ENV = "BRICKSMITH_UNIT_KEEP"
#: The payload key a run-job task carries once its job, deployed by another unit, has been resolved to an id.
RESOLVED_JOB_ID = "job_id"


def _require() -> None:
    try:
        import databricks.bundles  # noqa: F401, PLC0415 - presence check only  # pyright: ignore[reportMissingImports]
    except ImportError as error:
        msg = "bundle resources need databricks-bundles; install it with: pip install 'bricksmith[bundle]'"
        raise MissingExtraError(msg) from error


def _library(item: str, *, jar: bool = False) -> dict[str, Any]:
    """Return the cluster library entry of a dependency: ``.whl`` and ``.jar`` by suffix, else a pip requirement."""
    if jar or item.endswith(".jar"):
        return {"jar": item}
    return {"whl": item} if item.endswith(".whl") else {"pypi": {"package": item}}


def _libraries(job: JobResource) -> list[dict[str, Any]]:
    """Return what every code task of a clustered job installs: the job's shared dependency lists."""
    return [
        *(_library(item) for item in job.environment.dependencies),
        *(_library(item, jar=True) for item in job.environment.java_dependencies),
    ]


def _task(task: JobTask, job: JobResource) -> dict[str, Any]:  # noqa: C901
    """Return the dictionary form of one job task (the shape ``Task.from_dict`` reads)."""
    fields: dict[str, Any] = {"task_key": task.key}
    if task.depends_on:
        fields["depends_on"] = [
            {"task_key": d.key, **({"outcome": d.outcome} if d.outcome else {})} for d in task.depends_on
        ]
    if job.cluster is not None:
        if task.kind in CLUSTER_KINDS:
            fields["job_cluster_key"] = job.cluster.key
            if libraries := _libraries(job):
                fields["libraries"] = libraries
    elif task.kind in ENVIRONMENT_KINDS:
        fields["environment_key"] = ENVIRONMENT_KEY
    if task.timeout_seconds:
        fields["timeout_seconds"] = task.timeout_seconds
    if task.max_retries:
        fields["max_retries"] = task.max_retries
    if task.kind == KIND_BRICKSMITH:
        fields["python_wheel_task"] = {
            "package_name": PACKAGE,
            "entry_point": ENTRY_POINT,
            "parameters": list(task.parameters),
        }
    elif task.kind == KIND_RUN_JOB:
        resolved = task.payload.get(RESOLVED_JOB_ID)
        fields["run_job_task"] = {"job_id": resolved if resolved is not None else f"${{resources.jobs.{task.job}.id}}"}
    elif task.kind == KIND_FOR_EACH and task.inner is not None:
        fields["for_each_task"] = {**task.payload, "task": _task(task.inner, job)}
    elif task.kind in JOB_FIELDS and task.kind != KIND_FOR_EACH:
        fields[JOB_FIELDS[task.kind]] = dict(task.payload)
    else:
        msg = f"unsupported task kind {task.kind!r}"
        raise ValidationError(msg)
    return fields


def _pause(paused: bool) -> str:  # noqa: FBT001 - a plain flag from the model
    return "PAUSED" if paused else "UNPAUSED"


def _environment_spec(job: JobResource) -> dict[str, Any]:
    spec: dict[str, Any] = {
        "environment_version": job.environment.version,
        "dependencies": list(job.environment.dependencies),
    }
    if job.environment.java_dependencies:
        spec["java_dependencies"] = list(job.environment.java_dependencies)
    return spec


#: Per cloud, the attributes key and the availability that keeps the first node (the driver) on demand and puts every
#: executor on spot capacity with an on-demand fallback.
SPOT_ATTRIBUTES = {
    "aws": ("aws_attributes", "SPOT_WITH_FALLBACK"),
    "azure": ("azure_attributes", "SPOT_WITH_FALLBACK_AZURE"),
    "gcp": ("gcp_attributes", "PREEMPTIBLE_WITH_FALLBACK_GCP"),
}


def _new_cluster(cluster: ClusterResource) -> dict[str, Any]:
    """Return the ``new_cluster`` body; the single-node preset sets the profile, master and tag unless overridden.

    With ``spot_executors`` the cloud's attributes put the driver on demand (``first_on_demand = 1``) and the
    executors on spot with fallback; without it no attributes key is written.
    """
    spec: dict[str, Any] = {
        "spark_version": cluster.spark_version,
        "node_type_id": cluster.node_type_id,
        "data_security_mode": cluster.data_security_mode,
    }
    conf, tags = dict(cluster.spark_conf), dict(cluster.custom_tags)
    if cluster.single_node:
        spec["num_workers"] = 0
        conf = {"spark.databricks.cluster.profile": "singleNode", "spark.master": "local[*]", **conf}
        tags = {"ResourceClass": "SingleNode", **tags}
    elif cluster.max_workers:
        spec["autoscale"] = {"min_workers": cluster.min_workers, "max_workers": cluster.max_workers}
    else:
        spec["num_workers"] = cluster.num_workers
    if cluster.policy_id:
        spec["policy_id"] = cluster.policy_id
    if cluster.spot_executors:
        key, availability = SPOT_ATTRIBUTES[cluster.spot_executors]
        spec[key] = {"availability": availability, "first_on_demand": 1}
    if conf:
        spec["spark_conf"] = dict(sorted(conf.items()))
    if tags:
        spec["custom_tags"] = dict(sorted(tags.items()))
    return spec


def job_dict(job: JobResource) -> dict[str, Any]:  # noqa: C901
    """Return the dictionary form of a job (the shape ``Job.from_dict`` reads)."""
    data: dict[str, Any] = {
        "name": job.name,
        "max_concurrent_runs": job.max_concurrent_runs,
        "tasks": [_task(task, job) for task in job.tasks],
    }
    if job.cluster is None:
        data["environments"] = [{"environment_key": ENVIRONMENT_KEY, "spec": _environment_spec(job)}]
    else:
        data["job_clusters"] = [{"job_cluster_key": job.cluster.key, "new_cluster": _new_cluster(job.cluster)}]
    if job.timeout_seconds:
        data["timeout_seconds"] = job.timeout_seconds
    if job.schedule:
        data["schedule"] = {
            "quartz_cron_expression": job.schedule.cron,
            "timezone_id": job.schedule.timezone,
            "pause_status": _pause(job.schedule.paused),
        }
    if job.trigger:
        table_update: dict[str, Any] = {"table_names": list(job.trigger.tables), "condition": job.trigger.condition}
        if job.trigger.min_seconds:
            table_update["min_time_between_triggers_seconds"] = job.trigger.min_seconds
        if job.trigger.wait_seconds:
            table_update["wait_after_last_change_seconds"] = job.trigger.wait_seconds
        data["trigger"] = {"pause_status": _pause(job.trigger.paused), "table_update": table_update}
    if job.notifications:
        events = {
            "on_start": job.notifications.on_start,
            "on_success": job.notifications.on_success,
            "on_failure": job.notifications.on_failure,
        }
        data["email_notifications"] = {name: list(value) for name, value in events.items() if value}
    if job.run_as:
        data["run_as"] = (
            {"user_name": job.run_as.user}
            if job.run_as.user
            else {"service_principal_name": job.run_as.service_principal}
        )
    if job.budget_policy_id:
        data["budget_policy_id"] = job.budget_policy_id
    if job.parameters:
        data["parameters"] = [{"name": k, "default": v} for k, v in sorted(job.parameters.items())]
    if job.tags:
        data["tags"] = dict(job.tags)
    return data


def genie_dict(space: GenieSpaceResource) -> dict[str, Any]:
    """Return the dictionary form of a Genie space (the shape ``GenieSpace.from_dict`` reads)."""
    return _present(
        {
            "title": space.title,
            "description": space.description,
            "warehouse_id": space.warehouse_id,
            "parent_path": space.parent_path,
            "serialized_space": space.serialized_space,
            "permissions": [
                {"level": item.level, f"{item.identity}_name": item.principal} for item in space.permissions
            ],
        }
    )


def _grants(owner: str) -> list[dict[str, Any]]:
    return [{"principal": owner, "privileges": ["ALL_PRIVILEGES"]}] if owner else []


def to_resources(resources: ResourceSet, project: Path | str = ".") -> Resources:
    """Convert a resource set to native bundle ``Resources``; unmanaged entries are referenced only.

    Relative paths in tasks resolve against ``project`` (the bundle root), not against this module.
    """
    _require()
    from databricks.bundles.catalogs import Catalog  # noqa: PLC0415  # pyright: ignore[reportMissingImports]
    from databricks.bundles.core import Location, Resources  # noqa: PLC0415  # pyright: ignore[reportMissingImports]
    from databricks.bundles.genie_spaces import GenieSpace  # noqa: PLC0415  # pyright: ignore[reportMissingImports]
    from databricks.bundles.jobs import Job  # noqa: PLC0415  # pyright: ignore[reportMissingImports]
    from databricks.bundles.schemas import Schema  # noqa: PLC0415  # pyright: ignore[reportMissingImports]
    from databricks.bundles.volumes import Volume  # noqa: PLC0415  # pyright: ignore[reportMissingImports]

    native = Resources()
    where = Location(file=str(Path(project).resolve() / PROJECT_FILE), line=1, column=1)
    for catalog in resources.catalogs:
        if catalog.managed:
            data = {"name": catalog.name, "comment": catalog.comment or None, "grants": _grants(catalog.owner)}
            native.add_catalog(catalog.key, Catalog.from_dict(cast("Any", _present(data))), location=where)
    for schema in resources.schemas:
        if schema.managed:
            data = {
                "catalog_name": schema.catalog,
                "name": schema.name,
                "comment": schema.comment or None,
                "grants": _grants(schema.owner),
            }
            native.add_schema(schema.key, Schema.from_dict(cast("Any", _present(data))), location=where)
    for volume in resources.volumes:
        if volume.managed:
            data = {
                "catalog_name": volume.catalog,
                "schema_name": volume.schema,
                "name": volume.name,
                "volume_type": volume.volume_type,
                "comment": volume.comment or None,
                "grants": _grants(volume.owner),
            }
            native.add_volume(volume.key, Volume.from_dict(cast("Any", _present(data))), location=where)
    for job in resources.jobs:
        native.add_job(job.key, Job.from_dict(cast("Any", job_dict(job))), location=where)
    for space in resources.genie_spaces:
        native.add_genie_space(space.key, GenieSpace.from_dict(cast("Any", genie_dict(space))), location=where)
    return native


def _present(data: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in data.items() if value not in (None, [], "")}


def resolved_job_ids(environ: Mapping[str, str] | None = None) -> dict[str, int]:
    """Read the job ids ``bricksmith bundle plan``/``apply`` resolved by name from :data:`JOB_IDS_ENV`."""
    raw = (os.environ if environ is None else environ).get(JOB_IDS_ENV, "")
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        data = None
    if not isinstance(data, dict) or not all(
        isinstance(name, str) and isinstance(value, int) and not isinstance(value, bool) for name, value in data.items()
    ):
        msg = f"{JOB_IDS_ENV} must be a JSON object mapping job names to job ids"
        raise ValidationError(msg)
    return cast("dict[str, int]", data)


def kept_addresses(environ: Mapping[str, str] | None = None) -> tuple[str, ...]:
    """Read the addresses a unit keeps while a migration unbinds them, from :data:`UNIT_KEEP_ENV`."""
    raw = (os.environ if environ is None else environ).get(UNIT_KEEP_ENV, "")
    if not raw:
        return ()
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        data = None
    if not isinstance(data, list) or not all(isinstance(item, str) for item in data):
        msg = f"{UNIT_KEEP_ENV} must be a JSON list of resource addresses"
        raise ValidationError(msg)
    return tuple(cast("list[str]", data))


def bind_started_jobs(resources: ResourceSet, started: Mapping[str, str], ids: Mapping[str, int]) -> ResourceSet:
    """Point every run-job task that starts a job of another unit at the id its name resolved to.

    ``started`` maps those job keys to their names; a name ``ids`` lacks is refused, so a unit never deploys a
    reference to a job that is not there.
    """
    missing = sorted({name for name in started.values() if name not in ids})
    if missing:
        names = ", ".join(missing)
        msg = (
            f"this unit starts jobs other units deploy ({names}), resolved by name at deploy time; "
            "deploy it with `bricksmith bundle plan --unit <unit> --save <file>` and `bricksmith bundle apply <file>`"
        )
        raise ValidationError(msg)

    def bind(task: JobTask) -> JobTask:
        inner = bind(task.inner) if task.inner is not None else None
        if task.kind == KIND_RUN_JOB and task.job in started:
            return replace(task, payload={**task.payload, RESOLVED_JOB_ID: ids[started[task.job]]}, inner=inner)
        return replace(task, inner=inner)

    jobs = tuple(replace(job, tasks=tuple(bind(task) for task in job.tasks)) for job in resources.jobs)
    return replace(resources, jobs=jobs)


def _project_root_keeping(root: Path, bundle: Bundle, keep: tuple[str, ...]) -> Resources:
    """Declare only the addresses a migration unbinds from the project-root bundle of a project that now has units."""
    assembly = build_resources(root, target=bundle.target)
    if not assembly.ok:
        details = "; ".join(item.text() for item in assembly.errors)
        msg = f"bundle resources are invalid ({len(assembly.errors)} error(s)): {details}"
        raise ValidationError(msg)
    return to_resources(unit_slice(assembly.resources, assembly.owners, "", keep=keep), root)


def load_resources(bundle: Bundle, project: Path | str = ".") -> Resources:
    """Return the project's native bundle resources for ``bundle.target``.

    Reference this from ``databricks.yml`` as ``python: resources: - "bricksmith.dab:load_resources"``.
    The project is the bundle root (the working directory the CLI runs in); in a project with deployment
    units, the bundle root is a unit's declared ``root`` and only that unit's resources are added. An
    invalid project raises :class:`ValidationError` listing every error, so nothing is deployed. Only
    resources are added; hand-written resources are never read, changed or removed. A job of another unit
    this unit starts is referenced by the id :data:`JOB_IDS_ENV` resolved from its name. A unit also declares the
    addresses :data:`UNIT_KEEP_ENV` lists, which a unit migration is unbinding from it. The project root of a
    project with units refuses, except while a migration lists the addresses it unbinds from the project-root bundle:
    it then declares exactly those.
    """
    _require()
    root, unit = locate(project)
    keep = kept_addresses()
    if unit is None and (units := load_settings(root).units):
        if not keep:
            names = ", ".join(f"{u.name} ({u.root})" for u in units)
            msg = f"this project declares deployment units; deploy from a unit's bundle root: {names}"
            raise ValidationError(msg)
        return _project_root_keeping(root, bundle, keep)
    keep = keep if unit is not None else ()
    assembly = build_resources(root, target=bundle.target, unit=unit, keep=keep)
    if not assembly.ok:
        details = "; ".join(item.text() for item in assembly.errors)
        msg = f"bundle resources are invalid ({len(assembly.errors)} error(s)): {details}"
        raise ValidationError(msg)
    resources = assembly.resources
    if assembly.started:
        resources = bind_started_jobs(resources, assembly.started, resolved_job_ids())
    return to_resources(resources, root)
