"""The monitoring app as a native bundle resource."""

from __future__ import annotations

import subprocess
import sys
from typing import Any

import pytest

from bricksmith.app.bundle import (
    PRIMARY_KEYS,
    app_command,
    lakebase_resources,
    load_resources,
    monitoring_app,
    synced_table_names,
)
from bricksmith.errors import ValidationError
from bricksmith.monitor.model.serving import SERVING_COLUMNS as MODEL_COLUMNS
from bricksmith.monitor.stability.serving import SERVING_COLUMNS as STABILITY_COLUMNS

pytest.importorskip("databricks.bundles")


def _app(resources: Any, key: str = "monitoring") -> Any:  # noqa: ANN401 - a native resource
    return resources.apps[key]


def _command(app: Any) -> list[str]:  # noqa: ANN401 - a native resource
    return [str(item) for item in app.config.command]


def _kwargs(**more: Any) -> dict[str, Any]:  # noqa: ANN401
    return {"warehouse_id": "w1", "scope": "main.monitoring", "allow_hosts": ("app.example.com",), **more}


def test_the_app_runs_on_behalf_of_with_the_scope_and_the_warehouse() -> None:
    app = _app(monitoring_app(**_kwargs()))
    assert app.name == "bricksmith-monitoring"
    assert _command(app) == [
        *("bricksmith", "app", "--on-behalf-of", "--warehouse", "w1", "--scope", "main.monitoring"),
        *("--allow-host", "app.example.com"),
    ]
    assert app.user_api_scopes == ["sql"]


def test_the_warehouse_is_bound_with_can_use_and_no_job_by_default() -> None:
    app = _app(monitoring_app(**_kwargs()))
    assert [r.name for r in app.resources] == ["warehouse"]
    assert app.resources[0].sql_warehouse.id == "w1"
    assert app.resources[0].sql_warehouse.permission.value == "CAN_USE"


def test_a_job_key_binds_the_bundle_job_with_can_manage_run_and_reaches_the_command() -> None:
    app = _app(monitoring_app(**_kwargs(job_key="stability_run")))
    job = app.resources[1]
    assert str(job.job.id) == "${resources.jobs.stability_run.id}"
    assert job.job.permission.value == "CAN_MANAGE_RUN"
    command = _command(app)
    assert command[command.index("--job") + 1] == "${resources.jobs.stability_run.id}"


def test_a_job_id_binds_the_job_the_same_way() -> None:
    app = _app(monitoring_app(**_kwargs(job_id="123")))
    assert str(app.resources[1].job.id) == "123"
    assert "--job" in _command(app)


def test_options_reach_the_command_and_the_postgres_scope_is_allowed() -> None:
    command = app_command(
        warehouse_id="w", scope="c.s", allow_hosts=["h"], monitors=["model"], role_groups=["operator=ops"],
        stability_prefix="st_", model_prefix="mm_",
    )  # fmt: skip
    assert command[-8:] == ["--monitor", "model", "--role-group", "operator=ops", *("--stability-prefix", "st_"),
                             *("--model-prefix", "mm_")]  # fmt: skip
    app = _app(monitoring_app(**_kwargs(scopes=("sql", "postgres"))))
    assert app.user_api_scopes == ["sql", "postgres"]


def test_permissions_and_a_second_app_key_pass_through() -> None:
    resources = monitoring_app(**_kwargs(permissions=[{"level": "CAN_USE", "group_name": "analysts"}], key="other"))
    assert _app(resources, "other").permissions[0].group_name == "analysts"


@pytest.mark.parametrize(
    "bad",
    [
        {"warehouse_id": ""},
        {"scope": ""},
        {"allow_hosts": ()},
        {"job_id": "1", "job_key": "j"},
        {"scopes": ("postgres",)},
        {"scopes": ("sql", "admin")},
        {"monitors": ("nope",)},
    ],
)
def test_invalid_input_is_refused(bad: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        monitoring_app(**_kwargs(**bad))


def test_load_resources_defers_every_target_to_bundle_variables() -> None:
    from databricks.bundles.core import Bundle  # noqa: PLC0415  # pyright: ignore[reportMissingImports]

    for target in ("dev", "prod"):
        app = _app(load_resources(Bundle(target=target)))
        assert str(app.resources[0].sql_warehouse.id) == "${var.warehouse_id}"
        assert _command(app)[-1] == "${var.app_allow_host}"
        assert "${var.monitoring_scope}" in _command(app)


def test_the_module_import_stays_light() -> None:
    code = "import sys, bricksmith.app.bundle as m; assert not {'databricks.bundles', 'fastapi'} & set(sys.modules)"
    assert subprocess.run([sys.executable, "-c", code], check=False).returncode == 0


# --- the Lakebase accelerator --------------------------------------------------------------------------------------

SYNC = ("lb.monitoring.stability_serving_status", "lb.monitoring.stability_serving_alerts")


def test_the_lakebase_binding_adds_the_database_the_postgres_scope_and_the_accelerator() -> None:
    app = _app(monitoring_app(**_kwargs(lakebase_instance="inst", lakebase_schema="monitoring", lakebase_sync=SYNC)))
    database = next(r for r in app.resources if r.name == "lakebase").database
    assert (database.instance_name, database.database_name) == ("inst", "databricks_postgres")
    assert str(getattr(database.permission, "value", database.permission)) == "CAN_CONNECT_AND_CREATE"
    assert list(app.user_api_scopes) == ["sql", "postgres"]
    command = _command(app)
    assert command[command.index("--serving") :] == [
        "--serving", "--lakebase-instance", "inst", "--lakebase-schema", "monitoring",
        "--lakebase-sync", SYNC[0], "--lakebase-sync", SYNC[1],
    ]  # fmt: skip


def test_without_lakebase_nothing_changes() -> None:
    app = _app(monitoring_app(**_kwargs(scopes=("sql", "postgres"))))
    assert [r.name for r in app.resources] == ["warehouse"]
    assert "--serving" not in _command(app)
    assert "--lakebase-instance" not in _command(app)
    with_scope = _app(monitoring_app(**_kwargs(lakebase_instance="inst", scopes=("sql", "postgres"))))
    assert list(with_scope.user_api_scopes) == ["sql", "postgres"]


def test_serving_alone_passes_the_flag_without_lakebase() -> None:
    app = _app(monitoring_app(**_kwargs(serving=True)))
    command = _command(app)
    assert [r.name for r in app.resources] == ["warehouse"]
    assert command.count("--serving") == 1
    assert "--lakebase-instance" not in command
    assert "--serving" not in _command(_app(monitoring_app(**_kwargs())))
    with_lakebase = _command(_app(monitoring_app(**_kwargs(serving=True, lakebase_instance="inst"))))
    assert with_lakebase.count("--serving") == 1


@pytest.mark.parametrize(
    "bad", [{"lakebase_sync": SYNC}, {"lakebase_schema": "s"}, {"lakebase_instance": "i", "lakebase_database": ""}]
)
def test_lakebase_options_without_an_instance_or_database_are_refused(bad: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        monitoring_app(**_kwargs(**bad))


def test_lakebase_resources_declare_the_instance_catalog_and_snapshot_synced_tables() -> None:
    resources = lakebase_resources(scope="main.monitoring", catalog="lb", schema="monitoring")
    instance: Any = resources.database_instances["monitoring_lakebase"]
    assert (instance.name, instance.capacity) == ("bricksmith-monitoring", "CU_1")
    catalog: Any = resources.database_catalogs["monitoring_lakebase"]
    assert (catalog.name, catalog.database_instance_name, catalog.database_name) == (
        "lb", "bricksmith-monitoring", "databricks_postgres",
    )  # fmt: skip
    assert catalog.create_database_if_not_exists
    tables: dict[str, Any] = dict(resources.synced_database_tables)
    assert len(tables) == 8
    status = tables["monitoring_lakebase_stability_serving_status"]
    assert status.name == "lb.monitoring.stability_serving_status"
    assert status.spec.source_table_full_name == "main.monitoring.stability_serving_status"
    assert list(status.spec.primary_key_columns) == ["dataset"]
    assert str(getattr(status.spec.scheduling_policy, "value", status.spec.scheduling_policy)) == "SNAPSHOT"
    assert status.database_instance_name == "bricksmith-monitoring"
    assert status.logical_database_name == "databricks_postgres"
    model = tables["monitoring_lakebase_model_serving_alerts"]
    assert model.spec.source_table_full_name == "main.monitoring.model_monitoring_serving_alerts"
    assert list(model.spec.primary_key_columns) == ["model", "alert_id"]


def test_every_primary_key_is_a_column_of_its_serving_table() -> None:
    for monitor, columns in (("stability", STABILITY_COLUMNS), ("model", MODEL_COLUMNS)):
        assert set(PRIMARY_KEYS[monitor]) == set(columns)
        for kind, key in PRIMARY_KEYS[monitor].items():
            assert key, (monitor, kind)
            assert set(key) <= set(columns[kind]), (monitor, kind)


def test_lakebase_resources_reuse_an_instance_override_keys_and_choose_monitors() -> None:
    resources = lakebase_resources(
        scope="${var.monitoring_scope}", catalog="lb", schema="mon", instance="shared", create_instance=False,
        monitors=("stability",), prefixes={"stability": "st_"},
        primary_keys={"stability_serving_status": ["dataset", "version"]},
    )  # fmt: skip
    assert resources.database_instances == {}
    tables: dict[str, Any] = dict(resources.synced_database_tables)
    assert sorted(tables) == sorted(f"monitoring_lakebase_stability_{k}" for k in PRIMARY_KEYS["stability"])
    status = tables["monitoring_lakebase_stability_serving_status"]
    assert status.name == "lb.mon.st_serving_status"
    assert status.spec.source_table_full_name == "${var.monitoring_scope}.st_serving_status"
    assert list(status.spec.primary_key_columns) == ["dataset", "version"]
    assert synced_table_names("lb", "mon", ("model",)) == {
        f"model_{k}": f"lb.mon.model_monitoring_{k}" for k in PRIMARY_KEYS["model"]
    }


@pytest.mark.parametrize(
    "bad",
    [
        {"catalog": "lb-x"},
        {"schema": "a.b"},
        {"monitors": ("drift",)},
        {"monitors": ()},
        {"scope": ""},
        {"primary_keys": {"unknown_table": ["a"]}},
    ],
)
def test_invalid_lakebase_resources_are_refused(bad: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        lakebase_resources(**{"scope": "main.monitoring", "catalog": "lb", "schema": "monitoring", **bad})
