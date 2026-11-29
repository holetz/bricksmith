"""The monitoring app as a native bundle resource."""

from __future__ import annotations

import subprocess
import sys
from typing import Any

import pytest

from bricksmith.app.bundle import app_command, load_resources, monitoring_app
from bricksmith.errors import ValidationError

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
