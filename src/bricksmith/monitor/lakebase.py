"""Start a snapshot update of the Lakebase synced tables that copy the serving tables, whatever the Lakebase model.

A synced table is a Unity Catalog name (``catalog.schema.table``) backed by a pipeline. A Lakebase Provisioned table
is read through the database API, an Autoscaling one through the Postgres API (``synced_tables/<name>``); both carry
the pipeline id in their status, and a snapshot update is a pipeline update. :func:`sync_tables` tries the Provisioned
form first, then the Autoscaling one, and starts one update per table.

A failure is returned per table, never raised: the serving tables are already written, and a copy that lags is
answered from the warehouse until the next sync.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

from bricksmith.monitor.errors import MonitorError

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*\.[A-Za-z_][A-Za-z0-9_]*\.[A-Za-z_][A-Za-z0-9_]*$")


def synced_names(value: object, what: str = "serving_sync") -> tuple[str, ...]:
    """Return the synced table names of a declaration (``catalog.schema.table`` each), refusing anything else."""
    if value is None:
        return ()
    items = [value] if isinstance(value, str) else value
    if not isinstance(items, list | tuple) or not all(isinstance(i, str) and _NAME.match(i) for i in items):
        msg = f"{what} must be a list of synced table names (catalog.schema.table), got {value!r}"
        raise MonitorError(msg)
    return tuple(dict.fromkeys(items))


def _pipeline(workspace: Any, name: str) -> str:  # noqa: ANN401 - a WorkspaceClient or a fake
    """Return the pipeline id behind a synced table, Provisioned first, then Autoscaling."""
    models = (
        ("provisioned", lambda: workspace.database.get_synced_database_table(name), "data_synchronization_status"),
        ("autoscaling", lambda: workspace.postgres.get_synced_table(f"synced_tables/{name}"), "status"),
    )
    errors: list[str] = []
    for model, read, field in models:
        try:
            pipeline = getattr(getattr(read(), field, None), "pipeline_id", None)
        except Exception as error:  # noqa: BLE001 - not this model's table: try the next, report both
            errors.append(f"{model}: {type(error).__name__}")
            continue
        if pipeline:
            return str(pipeline)
        errors.append(f"{model}: no pipeline yet")
    raise MonitorError("; ".join(errors))


def _why(error: Exception) -> str:
    """Return the package's own words, or the type of a platform error: its text can quote an address or a token."""
    return error.message if isinstance(error, MonitorError) else type(error).__name__


def sync_tables(workspace: Any, names: Iterable[str]) -> list[str]:  # noqa: ANN401 - a WorkspaceClient or a fake
    """Start a snapshot update of each synced table; return one ``name: error`` per table that could not start."""
    failed: list[str] = []
    for name in names:
        try:
            workspace.pipelines.start_update(_pipeline(workspace, name))
        except Exception as error:  # noqa: BLE001 - a sync is best effort, reported to the caller
            failed.append(f"{name}: {_why(error)}")
    return failed


def sync_after_serving(names: Sequence[str], workspace: Any = None) -> list[str]:  # noqa: ANN401 - a WorkspaceClient
    """Start the snapshot updates a run declared (``serving_sync``) through the run's own client.

    No client is never built here: without one the sync is reported and nothing starts.
    """
    if not names:
        return []
    if workspace is None:
        return ["lakebase sync: no workspace client in this run"]
    return sync_tables(workspace, names)


__all__ = ["sync_after_serving", "sync_tables", "synced_names"]
