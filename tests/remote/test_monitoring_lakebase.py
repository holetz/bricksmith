"""The Lakebase read accelerator on the selected workspace: synced serving tables answer like the warehouse.

One scenario, driven through the SDK (Lakebase Autoscaling: no instance to provision ahead): the four stability serving
tables are seeded in a test-owned schema; a test-owned Lakebase project receives them as snapshot-mode synced tables in
a second test-owned schema; every serving read through :class:`bricksmith.app.lakebase.Accelerator` (the caller's own
identity, a minted credential as the Postgres password) equals the same read on the warehouse; a new alert written to
the source reaches Lakebase once :func:`bricksmith.monitor.lakebase.sync_tables` starts the snapshot sync; a store
whose tables are missing, and the same store once the project is deleted, are answered by the warehouse and counted.
Synced tables, their pipeline, the project and both schemas are removed on every exit path, and the test fails when
anything is left over.
"""
# ruff: noqa: PT018 - dense assertions; SQL over test-owned schemas

from __future__ import annotations

import secrets
import sys
import time
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.app.lakebase import Accelerated, Accelerator, Store, autoscaling_minter
from bricksmith.clients import import_extra
from bricksmith.monitor.lakebase import sync_tables
from bricksmith.monitor.stability.ops import Operations
from bricksmith.monitor.stability.serving import SERVING_COLUMNS
from bricksmith.monitor.stability.sql import SqlRunner
from bricksmith.preflight import create_owned_schema, remove_owned_schema, unique_schema_name

if TYPE_CHECKING:
    from collections.abc import Iterator

    from bricksmith.clients import Clients
    from bricksmith.context import ExecutionContext

pytest.importorskip("psycopg_pool")

DATABASE = "databricks_postgres"
PREFIX = "stability_"
SYNC_TIMEOUT = 1800
#: The integer columns of the seeded serving tables; every other column is a string (as the audit columns are).
INTEGERS = {
    "severity_score", "status_rank", "red", "yellow", "row_count", "open_alerts", "severity_rank", "points", "alerts",
    "critical_alerts", "metrics",
}  # fmt: skip
KEYS = {
    "serving_status": ("dataset",),
    "serving_alerts": ("dataset", "alert_id"),
    "serving_series_index": ("dataset", "version", "segment", "column", "metric"),
    "serving_incidents": ("dataset", "period"),
}
SERVED_AT = "2026-06-02T10:00:00+00:00"


def _value(column: str, row: int) -> str:
    if column in INTEGERS:
        return f"CAST({row + 1} AS BIGINT)"
    if column == "upstream":
        return "CAST(NULL AS STRING)"
    if column == "served_at":
        return f"'{SERVED_AT}'"
    if column == "dataset":
        return f"'{('orders', 'items')[row % 2]}'"
    return f"'{column.replace('_', '-')}-{row}'"


def _seed(kind: str, rows: int = 2) -> str:
    columns = SERVING_COLUMNS[kind]
    selects = [", ".join(f"{_value(c, row)} AS `{c}`" for c in columns) for row in range(rows)]
    return " UNION ALL ".join(f"SELECT {select}" for select in selects)


def _warehouse(clients: Clients) -> str:
    found = [w for w in clients.workspace().warehouses.list() if getattr(w, "enable_serverless_compute", False)]
    assert found, "the selected workspace has no serverless SQL warehouse"
    return str(found[0].id)


def _state(table: Any) -> str:  # noqa: ANN401 - an SDK synced table
    status = getattr(table, "status", None)
    return str(getattr(getattr(status, "detailed_state", None), "value", getattr(status, "detailed_state", "")))


class Lakebase:
    """A test-owned Lakebase Autoscaling project and the synced tables made in it; :meth:`remove` undoes both."""

    def __init__(self, clients: Clients, catalog: str) -> None:
        self.workspace, self.catalog = clients.workspace(), catalog
        self.project_id = f"bricksmith-ci-{secrets.token_hex(4)}"
        self.project = f"projects/{self.project_id}"
        self.synced: list[str] = []
        self.pipelines: set[str] = set()
        self.branch = self.endpoint = self.host = ""

    def create(self) -> None:
        postgres = import_extra("databricks.sdk.service.postgres", "sdk")
        spec = postgres.ProjectSpec(display_name=self.project_id, pg_version=17)
        project = postgres.Project(spec=spec)
        made = self.workspace.postgres.create_project(project=project, project_id=self.project_id).wait()
        self.branch = str(getattr(made.status, "default_branch", "") or f"{self.project}/branches/production")
        endpoints = list(self.workspace.postgres.list_endpoints(parent=self.branch))
        assert endpoints, f"{self.branch} has no endpoint"
        self.endpoint = str(endpoints[0].name)
        hosts = getattr(endpoints[0].status, "hosts", None)
        self.host = str(getattr(hosts, "host", "") or "")
        assert self.host, f"{self.endpoint} has no host"

    def sync(self, source: str, schema: str, table: str, keys: tuple[str, ...]) -> str:
        """Create the snapshot-mode synced table ``catalog.schema.table`` of ``source``, on the shared pipeline if any.

        The first table creates the pipeline and is waited for; the next ones join it and are synced by
        :meth:`refresh`.
        """
        postgres = import_extra("databricks.sdk.service.postgres", "sdk")

        name = f"{self.catalog}.{schema}.{table}"
        shared = next(iter(self.pipelines), None)
        spec = postgres.SyncedTableSyncedTableSpec(
            branch=self.branch,
            postgres_database=DATABASE,
            source_table_full_name=source,
            primary_key_columns=list(keys),
            scheduling_policy=postgres.SyncedTableSyncedTableSpecSyncedTableSchedulingPolicy.SNAPSHOT,
            create_database_objects_if_missing=True,
            existing_pipeline_id=shared,
            new_pipeline_spec=None
            if shared
            else postgres.NewPipelineSpec(storage_catalog=self.catalog, storage_schema=source.split(".")[1]),
        )
        self.synced.append(name)
        self.workspace.postgres.create_synced_table(postgres.SyncedTable(spec=spec), synced_table_id=name)
        if not shared:
            self.pipelines.add(self.wait_online(name))
        return name

    def refresh(self, names: list[str]) -> None:
        """Start one update of the shared pipeline and wait until every table in ``names`` holds its snapshot."""
        pipeline = next(iter(self.pipelines))
        try:
            self.workspace.pipelines.start_update(pipeline_id=pipeline)
        except Exception as error:  # noqa: BLE001 - joining the pipeline may already have started an update
            sys.stderr.write(f"start update {pipeline}: {error}\n")
        for name in names:
            self.wait_online(name)

    def state(self, name: str) -> str:
        """Return the synced table's state and message, for a failure's evidence."""
        table = self.workspace.postgres.get_synced_table(f"synced_tables/{name}")
        return f"{_state(table)}: {getattr(table.status, 'message', '')}"

    def wait_online(self, name: str) -> str:
        """Wait until ``name`` is online (its initial snapshot loaded); return its pipeline id."""
        deadline = time.monotonic() + SYNC_TIMEOUT
        state = ""
        while time.monotonic() < deadline:
            try:
                table = self.workspace.postgres.get_synced_table(f"synced_tables/{name}")
            except Exception as error:  # noqa: BLE001 - just created: not readable yet
                state = str(error)
                time.sleep(15)
                continue
            state, status = _state(table), table.status
            assert "FAILED" not in state, (name, state, getattr(status, "message", ""))
            if "ONLINE" in state and "UPDATING" not in state and "TRIGGERED" not in state:
                return str(getattr(status, "pipeline_id", "") or "")
            time.sleep(15)
        pytest.fail(f"{name} not online after {SYNC_TIMEOUT}s: {state}", pytrace=False)

    def delete_project(self) -> None:
        """Delete the project for good (idempotent: an absent project is only logged)."""
        try:
            self.workspace.postgres.delete_project(self.project, purge=True).wait()
        except Exception as error:  # noqa: BLE001 - the listing in remove decides
            sys.stderr.write(f"delete project {self.project}: {error}\n")

    def remove(self) -> list[str]:
        """Delete the synced tables, their pipeline and the project; return what is left over."""
        leftovers: list[str] = []
        for name in self.synced:
            try:
                self.workspace.postgres.delete_synced_table(f"synced_tables/{name}")
            except Exception as error:  # noqa: BLE001 - an absent table is fine; the listing below decides
                sys.stderr.write(f"delete synced table {name}: {error}\n")
        for pipeline in self.pipelines:
            try:
                self.workspace.pipelines.delete(pipeline_id=pipeline)
            except Exception as error:  # noqa: BLE001 - the synced tables' deletion may have removed it
                sys.stderr.write(f"delete pipeline {pipeline}: {error}\n")
        self.delete_project()
        alive = [p for p in self.workspace.postgres.list_projects() if str(p.name) == self.project]
        if alive and getattr(alive[0], "delete_time", None) is None:
            leftovers.append(self.project)
        for pipeline in self.pipelines:
            try:
                found = self.workspace.pipelines.get(pipeline_id=pipeline)
            except Exception:  # noqa: BLE001, S112 - gone
                continue
            if str(getattr(found, "state", "")).upper().find("DELETED") < 0:
                leftovers.append(f"pipeline {pipeline}")
        return leftovers


@pytest.fixture
def lakebase(remote_context: ExecutionContext, remote_clients: Clients) -> Iterator[tuple[Lakebase, str]]:
    """Yield a test-owned Lakebase project and the test-owned schema its synced tables live in; remove both."""
    catalog = remote_context.catalog or ""
    schema = unique_schema_name(remote_context.schema_prefix or "bricksmith_ci")
    workspace = remote_clients.workspace()
    created = Lakebase(remote_clients, catalog)
    create_owned_schema(workspace, catalog, schema)
    try:
        created.create()
        yield created, schema
    finally:
        leftovers = created.remove() + remove_owned_schema(workspace, catalog, schema)
        if leftovers:
            sys.stderr.write("LEFTOVERS: " + "; ".join(leftovers) + "\n")
            pytest.fail("cleanup incomplete: " + "; ".join(leftovers), pytrace=False)


def test_the_synced_serving_tables_answer_like_the_warehouse(
    remote_context: ExecutionContext, remote_clients: Clients, test_schema: str, lakebase: tuple[Lakebase, str]
) -> None:
    store_project, synced_schema = lakebase
    catalog = remote_context.catalog or ""
    scope = f"{catalog}.{test_schema}"
    workspace = remote_clients.workspace()
    sql = SqlRunner(workspace, _warehouse(remote_clients))
    for kind in SERVING_COLUMNS:
        sql.run(f"CREATE OR REPLACE TABLE {scope}.{PREFIX}{kind} AS {_seed(kind)}")
    for state in ("actions", "marks"):  # the warehouse's data version also probes the decisions
        sql.run(f"CREATE OR REPLACE TABLE {scope}.{PREFIX}{state} (`created_at` STRING)")
    names = [
        store_project.sync(f"{scope}.{PREFIX}{kind}", synced_schema, f"{PREFIX}{kind}", KEYS[kind])
        for kind in SERVING_COLUMNS
    ]
    store_project.refresh(names[1:])

    warehouse = Operations(sql, scope, prefix=PREFIX, serving=True)
    user = str(workspace.current_user.me().user_name)
    store = Store(host=store_project.host, database=DATABASE, schema=synced_schema)
    accelerator = Accelerator(store)
    try:
        ops = accelerator.wrap({"stability": warehouse}, user, autoscaling_minter(workspace, store_project.endpoint))
        accelerated = ops["stability"]
        assert isinstance(accelerated, Accelerated)
        for read, args in (("status", ()), ("alerts", ()), ("alerts", ("orders",)), ("incidents", ()),
                           ("series_index", ("items",))):  # fmt: skip
            expected = getattr(warehouse, read)(*args)
            assert expected, (read, args)
            assert getattr(accelerated, read)(*args) == expected, (read, args)
        report = accelerator.snapshot()
        assert report["reads"] == 5 and report["fallbacks"] == 0, report
        assert accelerated.version().startswith(f"lb:{SERVED_AT}|"), accelerated.version()

        # A new alert in the source reaches Lakebase once the snapshot sync is started.
        alerts = names[list(SERVING_COLUMNS).index("serving_alerts")]
        sql.run(f"CREATE OR REPLACE TABLE {scope}.{PREFIX}serving_alerts AS {_seed('serving_alerts', 3)}")
        assert sync_tables(workspace, [alerts]) == []
        deadline, seen = time.monotonic() + SYNC_TIMEOUT, 0
        while time.monotonic() < deadline:
            seen = len(accelerated.alerts())
            if seen == 3:
                break
            assert "FAILED" not in store_project.state(alerts), store_project.state(alerts)
            time.sleep(15)
        assert seen == 3, (seen, store_project.state(alerts))
        assert accelerated.alerts() == warehouse.alerts()
        assert accelerator.snapshot()["fallbacks"] == 0
    finally:
        accelerator.pools.close()

    # A store whose tables are missing is answered by the warehouse, and the fallback is counted.
    minter = autoscaling_minter(workspace, store_project.endpoint)
    missing = Store(host=store_project.host, database=DATABASE, schema="bricksmith_missing")
    _assert_fallback(missing, warehouse, user, minter, ("status",))
    # With the project deleted, the same store is answered by the warehouse, and the fallback is counted.
    store_project.delete_project()
    _assert_fallback(store, warehouse, user, minter, ("status", "alerts"))


def _assert_fallback(store: Store, warehouse: Operations, user: str, minter: Any, reads: tuple[str, ...]) -> None:  # noqa: ANN401
    """Every read in ``reads`` through ``store`` equals the warehouse's, each one counted as a fallback."""
    accelerator = Accelerator(store)
    try:
        ops = accelerator.wrap({"stability": warehouse}, user, minter)["stability"]
        for read in reads:
            assert getattr(ops, read)() == getattr(warehouse, read)(), read
        report = accelerator.snapshot()
        assert report["fallbacks"] == len(reads) and report["reads"] == 0 and report["last_error"], report
    finally:
        accelerator.pools.close()
