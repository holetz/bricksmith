"""The installed ``databricks-bundles`` expresses every job task type a workflow base emits.

Skipped where ``databricks-bundles`` is missing (it is in the ``remote`` group, not the default dev
environment). Run with ``uv run --with databricks-bundles pytest <this file>``.
"""

from __future__ import annotations

from typing import Any

import pytest

jobs: Any = pytest.importorskip("databricks.bundles.jobs")

#: Per workflow base, the job task field and the payload bricksmith emits for it.
PAYLOADS: dict[str, tuple[str, dict[str, Any]]] = {
    "Notebook": ("notebook_task", {"notebook_path": "nb/load", "base_parameters": {"day": "1"}}),
    "PythonScript": ("spark_python_task", {"python_file": "jobs/run.py", "parameters": ["--x", "1"]}),
    "PythonWheel": (
        "python_wheel_task",
        {"package_name": "pkg", "entry_point": "main", "parameters": ["--x"]},
    ),
    "SparkJar": ("spark_jar_task", {"main_class_name": "com.example.Main", "parameters": ["a"]}),
    "SparkSubmit": ("spark_submit_task", {"parameters": ["--class", "com.example.Main", "app.jar"]}),
    "Sql query": ("sql_task", {"warehouse_id": "w1", "query": {"query_id": "q1"}}),
    "Sql file": ("sql_task", {"warehouse_id": "w1", "file": {"path": "sql/refresh.sql"}}),
    "Sql alert": ("sql_task", {"warehouse_id": "w1", "alert": {"alert_id": "a1"}}),
    "Dbt": (
        "dbt_task",
        {"commands": ["dbt run"], "project_directory": "dbt", "warehouse_id": "w1", "catalog": "c", "schema": "s"},
    ),
    "Pipeline": ("pipeline_task", {"pipeline_id": "p1", "full_refresh": True}),
    "Condition": ("condition_task", {"op": "EQUAL_TO", "left": "{{job.parameters.mode}}", "right": "full"}),
    "ForEach": (
        "for_each_task",
        {
            "inputs": '["a", "b"]',
            "concurrency": 2,
            "task": {"task_key": "inner", "notebook_task": {"notebook_path": "nb/one"}},
        },
    ),
    "RunJob": ("run_job_task", {"job_id": "${resources.jobs.other.id}"}),
    "Dashboard": ("dashboard_task", {"dashboard_id": "d1", "warehouse_id": "w1"}),
    "PowerBi": (
        "power_bi_task",
        {
            "connection_resource_name": "pbi",
            "power_bi_model": {"workspace_name": "ws", "model_name": "sales"},
            "tables": [{"catalog": "c", "schema": "s", "name": "t"}],
            "warehouse_id": "w1",
            "refresh_after_update": True,
        },
    ),
    "CleanRoomNotebook": (
        "clean_rooms_notebook_task",
        {"clean_room_name": "room", "notebook_name": "nb", "notebook_base_parameters": {"k": "v"}},
    ),
}


@pytest.mark.parametrize("base", sorted(PAYLOADS))
def test_the_bundles_task_accepts_the_emitted_fields(base: str) -> None:
    field, payload = PAYLOADS[base]
    data = {"task_key": "t", "depends_on": [{"task_key": "c", "outcome": "true"}], field: payload}
    native = jobs.Task.from_dict(data)
    assert getattr(native, field) is not None
    assert native.as_dict() == data
