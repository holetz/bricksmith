"""A period job passes its ``period`` parameter and its start date to every bricksmith task of the job."""

from __future__ import annotations

import textwrap
from typing import TYPE_CHECKING, Any

from bricksmith.dab import build_resources
from bricksmith.dab.adapter import job_dict

if TYPE_CHECKING:
    from pathlib import Path

TASKS = """
    from bricksmith.tasks import SliceTable, Task


    class MonthlySales(SliceTable):
        schema = {"id": "bigint", "closing": "date"}
        partition_by = "closing"
        period = "month_end"

        def build(self, ctx): ...


    class Lookup(Task):
        outputs = "lookup"

        def run(self, ctx): ...
"""
BUNDLE = """
[bundle]
wheel = "dist/bricksmith-0.0.0-py3-none-any.whl"
"""


def _job(root: Path, job: str) -> dict[str, Any]:
    path = root / "catalogs/main/sales/tables.py"
    path.parent.mkdir(parents=True)
    path.write_text(textwrap.dedent(TASKS), encoding="utf-8")
    (root / "bricksmith.toml").write_text(BUNDLE + textwrap.dedent(job), encoding="utf-8")
    assembly = build_resources(root)
    assert assembly.ok, assembly.diagnostics
    return job_dict(assembly.resources.jobs[0])


def test_a_period_job_emits_the_parameter_and_passes_it_to_each_bricksmith_task(tmp_path: Path) -> None:
    monthly = _job(tmp_path, '[jobs.monthly]\nselect = ["main.sales.*"]')
    assert monthly["parameters"] == [{"name": "period", "default": ""}]
    for task in monthly["tasks"]:
        assert task["python_wheel_task"]["parameters"][-4:] == [
            "--today", "{{job.start_time.iso_date}}", "--period", "{{job.parameters.period}}"
        ]  # fmt: skip


def test_a_job_without_period_tasks_has_no_period_parameter(tmp_path: Path) -> None:
    lookup = _job(tmp_path, '[jobs.lookup]\nselect = ["main.sales.lookup"]')
    assert "parameters" not in lookup
    assert "--period" not in lookup["tasks"][0]["python_wheel_task"]["parameters"]
    assert "--today" not in lookup["tasks"][0]["python_wheel_task"]["parameters"]


def test_a_declared_period_parameter_keeps_its_default(tmp_path: Path) -> None:
    tagged = _job(tmp_path, '[jobs.tagged]\nselect = ["main.sales.*"]\nparameters = { period = "2026-01-31" }')
    assert tagged["parameters"] == [{"name": "period", "default": "2026-01-31"}]


def test_a_declared_reprocess_parameter_reaches_each_bricksmith_task_as_the_entrypoint_option(tmp_path: Path) -> None:
    job = _job(tmp_path, '[jobs.lookup]\nselect = ["main.sales.lookup"]\nparameters = { reprocess = "" }')
    assert job["parameters"] == [{"name": "reprocess", "default": ""}]
    assert job["tasks"][0]["python_wheel_task"]["parameters"][-2:] == ["--reprocess", "{{job.parameters.reprocess}}"]


def test_a_job_without_a_reprocess_parameter_passes_no_reprocess_option(tmp_path: Path) -> None:
    job = _job(tmp_path, '[jobs.lookup]\nselect = ["main.sales.lookup"]')
    assert "--reprocess" not in job["tasks"][0]["python_wheel_task"]["parameters"]
