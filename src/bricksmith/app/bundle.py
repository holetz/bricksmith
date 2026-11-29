"""The monitoring workspace app as a native bundle resource (decision 0002: Python resources, no generated YAML).

``databricks-bundles`` (the ``bundle`` extra) is imported inside the functions that need it. Reference
:func:`load_resources` from ``databricks.yml`` under ``python: resources:`` as ``bricksmith.app.bundle:load_resources``
and declare the bundle variables ``warehouse_id``, ``monitoring_scope`` and ``app_allow_host`` per target, or call
:func:`monitoring_app` from a resource function of your own to choose every value.

The app binds an existing SQL warehouse (``CAN_USE``) and, when asked, an existing job (``CAN_MANAGE_RUN``) the
reprocess action starts. The platform forwards the calling user's token for the declared ``user_api_scopes``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

from bricksmith.errors import MissingExtraError, ValidationError

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from databricks.bundles.core import Bundle, Resources  # pyright: ignore[reportMissingImports]

DEFAULT_KEY = "monitoring"
DEFAULT_NAME = "bricksmith-monitoring"
WAREHOUSE_VARIABLE = "${var.warehouse_id}"
SCOPE_VARIABLE = "${var.monitoring_scope}"
ALLOW_HOST_VARIABLE = "${var.app_allow_host}"
WAREHOUSE_RESOURCE = "warehouse"
JOB_RESOURCE = "reprocess-job"
SCOPES = ("sql", "postgres")
MONITORS = ("stability", "model")


def _require() -> None:
    try:
        import databricks.bundles  # noqa: F401, PLC0415 - presence check only  # pyright: ignore[reportMissingImports]
    except ImportError as error:
        msg = "bundle resources need databricks-bundles; install it with: pip install 'bricksmith[bundle]'"
        raise MissingExtraError(msg) from error


def app_command(  # noqa: PLR0913 - one keyword per app option
    *,
    warehouse_id: str,
    scope: str,
    allow_hosts: Sequence[str],
    monitors: Sequence[str] = (),
    job_id: str = "",
    role_groups: Sequence[str] = (),
    stability_prefix: str = "",
    model_prefix: str = "",
) -> list[str]:
    """Return the app's command: ``bricksmith app --on-behalf-of`` with its options (values may be ``${...}``)."""
    command = ["bricksmith", "app", "--on-behalf-of", "--warehouse", warehouse_id, "--scope", scope]
    for host in allow_hosts:
        command += ["--allow-host", host]
    for monitor in monitors:
        command += ["--monitor", monitor]
    if job_id:
        command += ["--job", job_id]
    for item in role_groups:
        command += ["--role-group", item]
    if stability_prefix:
        command += ["--stability-prefix", stability_prefix]
    if model_prefix:
        command += ["--model-prefix", model_prefix]
    return command


def monitoring_app(  # noqa: PLR0913 - one keyword per app setting
    *,
    warehouse_id: str,
    scope: str,
    allow_hosts: Sequence[str],
    key: str = DEFAULT_KEY,
    name: str = DEFAULT_NAME,
    description: str = "Monitoring workspace: data stability and model health",
    source_code_path: str = ".",
    job_id: str = "",
    job_key: str = "",
    monitors: Sequence[str] = (),
    role_groups: Sequence[str] = (),
    stability_prefix: str = "",
    model_prefix: str = "",
    scopes: Sequence[str] = ("sql",),
    permissions: Sequence[Mapping[str, str]] = (),
) -> Resources:
    """Return the bundle resources holding the monitoring app, bound to a warehouse and optionally a job.

    ``warehouse_id`` and ``scope`` (``catalog.schema``) may be ``${var.*}`` references. The reprocess job is an id
    (``job_id``) or the key of a job the bundle defines (``job_key``, resolved as ``${resources.jobs.<key>.id}``);
    ``scopes`` are the user API scopes the platform forwards (``sql``, and ``postgres`` for a Lakebase accelerator).
    ``permissions`` are mappings such as ``{"level": "CAN_USE", "group_name": "analysts"}``.
    """
    _require()
    from databricks.bundles.apps import App  # noqa: PLC0415  # pyright: ignore[reportMissingImports]
    from databricks.bundles.core import Resources  # noqa: PLC0415  # pyright: ignore[reportMissingImports]

    if not warehouse_id or not scope or not allow_hosts:
        msg = "the monitoring app needs warehouse_id, scope and at least one allowed host"
        raise ValidationError(msg)
    if job_id and job_key:
        msg = "give the reprocess job as job_id or job_key, not both"
        raise ValidationError(msg)
    unknown = [item for item in (*scopes, *monitors) if item not in (*SCOPES, *MONITORS)]
    if unknown or not scopes or "sql" not in scopes:
        msg = f"scopes are {SCOPES} and must include sql, monitors are {MONITORS}; got {list(scopes)} {list(monitors)}"
        raise ValidationError(msg)
    job = job_id or (f"${{resources.jobs.{job_key}.id}}" if job_key else "")
    resources: list[dict[str, Any]] = [
        {"name": WAREHOUSE_RESOURCE, "sql_warehouse": {"id": warehouse_id, "permission": "CAN_USE"}}
    ]
    if job:
        resources.append({"name": JOB_RESOURCE, "job": {"id": job, "permission": "CAN_MANAGE_RUN"}})
    command = app_command(
        warehouse_id=warehouse_id,
        scope=scope,
        allow_hosts=allow_hosts,
        monitors=monitors,
        job_id=job,
        role_groups=role_groups,
        stability_prefix=stability_prefix,
        model_prefix=model_prefix,
    )
    data: dict[str, Any] = {
        "name": name,
        "description": description,
        "source_code_path": source_code_path,
        "config": {"command": command},
        "resources": resources,
        "user_api_scopes": list(scopes),
        "permissions": [dict(p) for p in permissions],
    }
    native = Resources()
    native.add_app(key, App.from_dict(cast("Any", data)))
    return native


def load_resources(bundle: Bundle) -> Resources:  # noqa: ARG001 - the signature a bundle resource loader has
    """Return the monitoring app parameterized by the bundle variables of the target.

    Reads ``warehouse_id``, ``monitoring_scope`` and ``app_allow_host`` as ``${var.*}`` references, so each target
    sets its own values in ``databricks.yml`` and the same definition deploys everywhere.
    """
    return monitoring_app(warehouse_id=WAREHOUSE_VARIABLE, scope=SCOPE_VARIABLE, allow_hosts=(ALLOW_HOST_VARIABLE,))


__all__ = ["app_command", "load_resources", "monitoring_app"]
