"""Each deployment unit pins a version of the project's code artifact, on synthetic projects."""

from __future__ import annotations

import re
import textwrap
from typing import TYPE_CHECKING

import pytest

from bricksmith.dab import build_resources
from bricksmith.dab.jobs import PROJECT_ROOT_REF
from bricksmith.errors import ConfigError

if TYPE_CHECKING:
    from pathlib import Path

    from bricksmith.dab.build import Assembly

HEADER = "from bricksmith.tasks import Task\n"

TASKS = {
    "catalogs/main/raw/pull.py": 'class Pull(Task):\n    outputs = "pulled"\n    def run(self, ctx): ...\n',
    "catalogs/main/sales/orders.py": 'class Orders(Task):\n    outputs = "orders"\n    def run(self, ctx): ...\n',
}

WHEEL = "dist/bricksmith-0.0.0-py3-none-any.whl"
SOURCE = "/Volumes/ops/release/wheels/shop-{version}-py3-none-any.whl"

JOBS = f"""
[bundle]
wheel = "{WHEEL}"

[jobs.load]
select = ["main.raw.*"]

[jobs.report]
select = ["main.sales.*"]
"""

ARTIFACT = f"""
[bundle.artifact]
package = "shop"
source = "{SOURCE}"
"""

UNITS = """
[units.ingest]
select = ["main.raw.*"]
version = "1.4.0"

[units.serve]
select = ["main.sales.*"]
version = "1.3.2"
"""


def write_project(root: Path, toml: str) -> Path:
    for relative, text in TASKS.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(HEADER + text, encoding="utf-8")
    (root / "bricksmith.toml").write_text(textwrap.dedent(toml), encoding="utf-8")
    return root


def codes(assembly: Assembly) -> set[str]:
    return {item.code for item in assembly.errors}


def test_a_unit_slice_runs_the_version_it_pins(tmp_path: Path) -> None:
    root = write_project(tmp_path, JOBS.replace("[jobs.load]", ARTIFACT + "\n[jobs.load]") + UNITS)
    ingest = build_resources(root, unit="ingest")
    assert ingest.ok, ingest.errors
    (job,) = ingest.resources.jobs
    assert job.environment.dependencies == ("/Volumes/ops/release/wheels/shop-1.4.0-py3-none-any.whl",)
    (task,) = job.tasks
    assert task.parameters[:2] == ("--project", "package:shop")
    assert PROJECT_ROOT_REF not in task.parameters
    (served,) = build_resources(root, unit="serve").resources.jobs
    assert served.environment.dependencies == ("/Volumes/ops/release/wheels/shop-1.3.2-py3-none-any.whl",)


def test_the_artifact_replaces_the_wheel_only_in_a_unit_slice(tmp_path: Path) -> None:
    root = write_project(tmp_path, JOBS.replace("[jobs.load]", ARTIFACT + "\n[jobs.load]") + UNITS)
    whole = build_resources(root)
    assert {job.environment.dependencies for job in whole.resources.jobs} == {(WHEEL,)}
    assert all(PROJECT_ROOT_REF in job.tasks[0].parameters for job in whole.resources.jobs)


def test_without_an_artifact_nothing_changes(tmp_path: Path) -> None:
    root = write_project(tmp_path, JOBS + UNITS.replace('version = "1.4.0"\n', "").replace('version = "1.3.2"\n', ""))
    (job,) = build_resources(root, unit="ingest").resources.jobs
    assert job.environment.dependencies == (WHEEL,)
    assert job.tasks[0].parameters[:2] == ("--project", PROJECT_ROOT_REF)


def test_the_artifact_alone_is_the_dependency(tmp_path: Path) -> None:
    toml = JOBS.replace(f'wheel = "{WHEEL}"\n', "").replace("[jobs.load]", ARTIFACT + "\n[jobs.load]") + UNITS
    assembly = build_resources(write_project(tmp_path, toml), unit="serve")
    assert "missing_wheel" not in codes(assembly)
    (job,) = assembly.resources.jobs
    assert job.environment.dependencies == ("/Volumes/ops/release/wheels/shop-1.3.2-py3-none-any.whl",)


def test_a_unit_running_bricksmith_tasks_must_pin(tmp_path: Path) -> None:
    toml = JOBS.replace("[jobs.load]", ARTIFACT + "\n[jobs.load]") + UNITS.replace('version = "1.3.2"\n', "")
    assembly = build_resources(write_project(tmp_path, toml))
    assert [item.subject for item in assembly.errors if item.code == "unpinned_unit"] == ["serve"]


@pytest.mark.parametrize(
    ("toml", "message"),
    [
        (JOBS + UNITS, "declare [bundle.artifact]"),
        (JOBS.replace("[jobs.load]", ARTIFACT + "\n[jobs.load]"), "declare [units]"),
        (JOBS.replace("[jobs.load]", ARTIFACT.replace("{version}", "x") + "\n[jobs.load]") + UNITS, "{version}"),
        (JOBS.replace("[jobs.load]", ARTIFACT.replace('"shop"', '"my-shop"') + "\n[jobs.load]") + UNITS, "package"),
        (JOBS.replace("[jobs.load]", ARTIFACT + "\n[jobs.load]") + UNITS.replace("1.4.0", "v1 4"), "version"),
    ],
)
def test_a_malformed_pin_is_refused(tmp_path: Path, toml: str, message: str) -> None:
    with pytest.raises(ConfigError, match=re.escape(message)):
        build_resources(write_project(tmp_path, toml))
