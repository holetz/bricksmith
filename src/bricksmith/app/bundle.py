"""The monitoring workspace app as a native bundle resource (decision 0002: Python resources, no generated YAML).

``databricks-bundles`` (the ``bundle`` extra) is imported inside the functions that need it. Reference
:func:`load_resources` from ``databricks.yml`` under ``python: resources:`` as ``bricksmith.app.bundle:load_resources``
and declare the bundle variables ``warehouse_id``, ``monitoring_scope`` and ``app_allow_host`` per target, or call
:func:`monitoring_app` from a resource function of your own to choose every value.

The app binds an existing SQL warehouse (``CAN_USE``) and, when asked, an existing job (``CAN_MANAGE_RUN``) the
reprocess action starts. The platform forwards the calling user's token for the declared ``user_api_scopes``.

The optional Lakebase read accelerator (:mod:`bricksmith.app.lakebase`) is declared in two parts:
:func:`lakebase_resources` returns a Lakebase Provisioned database instance, its database catalog and one
snapshot-mode synced table per serving table, and ``monitoring_app(lakebase_instance=...)`` binds the app to that
database (``CAN_CONNECT_AND_CREATE``), adds the ``postgres`` user scope and turns on ``--serving`` and the
accelerator in the command.
"""

from __future__ import annotations

import re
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
DATABASE_RESOURCE = "lakebase"
DEFAULT_INSTANCE = "bricksmith-monitoring"
DEFAULT_DATABASE = "databricks_postgres"
DEFAULT_LAKEBASE_KEY = "monitoring_lakebase"
PREFIXES = {"stability": "stability_", "model": "model_monitoring_"}
#: The primary key of each synced serving table, per monitor (one row per key in the serving table).
PRIMARY_KEYS: dict[str, dict[str, tuple[str, ...]]] = {
    "stability": {
        "serving_status": ("dataset",),
        "serving_alerts": ("dataset", "alert_id"),
        "serving_series_index": ("dataset", "version", "segment", "column", "metric"),
        "serving_incidents": ("dataset", "period"),
    },
    "model": {
        "serving_status": ("model", "model_version", "monitoring_period"),
        "serving_alerts": ("model", "alert_id"),
        "serving_series_index": ("model", "segment", "column", "metric"),
        "serving_incidents": ("model", "period"),
    },
}
_PLAIN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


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
    lakebase_instance: str = "",
    lakebase_schema: str = "",
    lakebase_sync: Sequence[str] = (),
    serving: bool = False,
) -> list[str]:
    """Return the app's command: ``bricksmith app --on-behalf-of`` with its options (values may be ``${...}``).

    ``serving`` adds ``--serving`` (the app reads the small serving tables the runs write) with no Lakebase needed; a
    ``lakebase_instance`` turns it on too and adds the accelerator's options. The database resource sets ``PGHOST``,
    ``PGPORT`` and ``PGDATABASE``, which the command reads.
    """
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
    if serving or lakebase_instance:
        command.append("--serving")
    if lakebase_instance:
        command += _lakebase_options(lakebase_instance, lakebase_schema, lakebase_sync)
    return command


def _lakebase_options(instance: str, schema: str, sync: Sequence[str]) -> list[str]:
    options = ["--lakebase-instance", instance]
    if schema:
        options += ["--lakebase-schema", schema]
    for name in sync:
        options += ["--lakebase-sync", name]
    return options


def synced_table_names(
    catalog: str, schema: str, monitors: Sequence[str] = MONITORS, prefixes: Mapping[str, str] | None = None
) -> dict[str, str]:
    """Return each serving table's synced table name, keyed ``<monitor>_<kind>``: ``catalog.schema.<prefix><kind>``."""
    chosen = {**PREFIXES, **(prefixes or {})}
    return {
        f"{monitor}_{kind}": f"{catalog}.{schema}.{chosen[monitor]}{kind}"
        for monitor in monitors
        for kind in PRIMARY_KEYS[monitor]
    }


def lakebase_resources(  # noqa: PLR0913 - one keyword per Lakebase setting
    *,
    scope: str,
    catalog: str,
    schema: str,
    instance: str = DEFAULT_INSTANCE,
    database: str = DEFAULT_DATABASE,
    capacity: str = "CU_1",
    key: str = DEFAULT_LAKEBASE_KEY,
    create_instance: bool = True,
    monitors: Sequence[str] = MONITORS,
    prefixes: Mapping[str, str] | None = None,
    primary_keys: Mapping[str, Sequence[str]] | None = None,
) -> Resources:
    """Return the Lakebase Provisioned resources of the accelerator: instance, database catalog and synced tables.

    Each serving table of ``scope`` (``catalog.schema`` of the monitors, may be a ``${var.*}``) is copied in snapshot
    mode to ``catalog.schema.<prefix><kind>``, the Postgres table ``"schema"."<prefix><kind>"`` of ``database`` on
    ``instance``. ``create_instance=False`` reuses an existing instance (only the catalog and tables are declared).
    ``primary_keys`` overrides a table's key by its ``<monitor>_<kind>`` name (default :data:`PRIMARY_KEYS`); the
    serving tables are rebuilt whole on every run, so a snapshot sync after each run keeps the copy exact.
    """
    _require()
    from databricks.bundles.core import Resources  # noqa: PLC0415  # pyright: ignore[reportMissingImports]
    from databricks.bundles.database_catalogs import DatabaseCatalog  # noqa: PLC0415  # pyright: ignore[reportMissingImports]
    from databricks.bundles.database_instances import DatabaseInstance  # noqa: PLC0415  # pyright: ignore[reportMissingImports]
    from databricks.bundles.synced_database_tables import (  # noqa: PLC0415  # pyright: ignore[reportMissingImports]
        SyncedDatabaseTable,
    )

    unknown = [item for item in monitors if item not in MONITORS]
    if not scope or not instance or not database or unknown or not monitors:
        msg = f"lakebase resources need scope, instance, database and monitors among {MONITORS}; got {list(monitors)}"
        raise ValidationError(msg)
    if not _PLAIN.match(catalog) or not _PLAIN.match(schema):
        msg = f"lakebase catalog and schema must be plain names, got {catalog!r} {schema!r}"
        raise ValidationError(msg)
    names = synced_table_names(catalog, schema, monitors, prefixes)
    keys = {f"{monitor}_{kind}": cols for monitor in monitors for kind, cols in PRIMARY_KEYS[monitor].items()}
    stray = sorted(set(primary_keys or {}) - set(keys))
    if stray:
        msg = f"primary_keys names unknown synced tables {stray}; known: {sorted(keys)}"
        raise ValidationError(msg)
    keys.update({name: tuple(cols) for name, cols in (primary_keys or {}).items()})
    native = Resources()
    if create_instance:
        native.add_database_instance(key, DatabaseInstance.from_dict({"name": instance, "capacity": capacity}))
    catalog_data = {
        "name": catalog, "database_instance_name": instance, "database_name": database,
        "create_database_if_not_exists": True,
    }  # fmt: skip
    native.add_database_catalog(key, DatabaseCatalog.from_dict(cast("Any", catalog_data)))
    for name, synced in names.items():
        source = f"{scope}.{synced.rsplit('.', 1)[-1]}"
        data = {
            "name": synced,
            "database_instance_name": instance,
            "logical_database_name": database,
            "spec": {
                "source_table_full_name": source,
                "primary_key_columns": list(keys[name]),
                "scheduling_policy": "SNAPSHOT",
                "create_database_objects_if_missing": True,
            },
        }
        native.add_synced_database_table(f"{key}_{name}", SyncedDatabaseTable.from_dict(cast("Any", data)))
    return native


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
    lakebase_instance: str = "",
    lakebase_database: str = DEFAULT_DATABASE,
    lakebase_schema: str = "",
    lakebase_sync: Sequence[str] = (),
    serving: bool = False,
) -> Resources:
    """Return the bundle resources holding the monitoring app, bound to a warehouse and optionally a job.

    ``warehouse_id`` and ``scope`` (``catalog.schema``) may be ``${var.*}`` references. The reprocess job is an id
    (``job_id``) or the key of a job the bundle defines (``job_key``, resolved as ``${resources.jobs.<key>.id}``);
    ``scopes`` are the user API scopes the platform forwards (``sql``, and ``postgres`` for a Lakebase accelerator).
    ``permissions`` are mappings such as ``{"level": "CAN_USE", "group_name": "analysts"}``.

    ``lakebase_instance`` (a Provisioned instance name, may be ``${resources.database_instances.<key>.name}``) binds
    the app to ``lakebase_database`` with ``CAN_CONNECT_AND_CREATE``, adds the ``postgres`` scope and turns on the
    accelerator over ``lakebase_schema``; ``lakebase_sync`` names the synced tables whose sync each write starts.

    ``serving=True`` passes ``--serving`` alone: the app reads status and alerts from the serving tables the monitors'
    runs write (declare ``serving: true`` there), straight from the warehouse and without Lakebase.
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
    if lakebase_instance:
        if not lakebase_database:
            msg = "the Lakebase binding needs a database"
            raise ValidationError(msg)
        binding = {"instance_name": lakebase_instance, "database_name": lakebase_database}
        resources.append({"name": DATABASE_RESOURCE, "database": {**binding, "permission": "CAN_CONNECT_AND_CREATE"}})
        scopes = (*scopes, "postgres") if "postgres" not in scopes else scopes
    elif lakebase_sync or lakebase_schema:
        msg = "lakebase_schema and lakebase_sync need lakebase_instance"
        raise ValidationError(msg)
    command = app_command(
        warehouse_id=warehouse_id,
        scope=scope,
        allow_hosts=allow_hosts,
        monitors=monitors,
        job_id=job,
        role_groups=role_groups,
        stability_prefix=stability_prefix,
        model_prefix=model_prefix,
        lakebase_instance=lakebase_instance,
        lakebase_schema=lakebase_schema,
        lakebase_sync=lakebase_sync,
        serving=serving,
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


__all__ = [
    "PRIMARY_KEYS",
    "app_command",
    "lakebase_resources",
    "load_resources",
    "monitoring_app",
    "synced_table_names",
]
