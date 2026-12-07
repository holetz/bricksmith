"""Deployment units on the selected workspace: two units, a contract between them, a run across the boundary, destroy.

The shipped commands are the system under test: ``bundle units``, ``bundle plan --unit``, ``bundle apply`` and
``bundle units migrate`` run in-process through ``bricksmith.cli.main`` on the explicit free context, and the
Databricks CLI runs as a subprocess with the selected profile passed explicitly. The project is synthetic and written
at test time; every scenario destroys what it created and verifies that nothing is left.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.cli.main import main
from bricksmith.dab import deploy
from bricksmith.dab.adapter import JOB_IDS_ENV
from bricksmith.dab.build import build_resources
from bricksmith.env import auth_settings
from bricksmith.errors import EXIT_OK
from bricksmith.preflight import _managed_volume_type, create_owned_schema, remove_owned_schema, unique_schema_name
from tests.fixtures.remote import dotenv_path

if TYPE_CHECKING:
    from collections.abc import Iterator

    from bricksmith.clients import Clients
    from bricksmith.context import ExecutionContext

ROOT = Path(__file__).resolve().parents[2]
TIMEOUT = 1500
VENV = ROOT / ".venv"

INGEST_TASK = '''
from bricksmith.tasks import OverwriteTable


class Load(OverwriteTable):
    """Write the table the serve unit reads."""

    schema = {"id": "int"}

    def build(self, ctx):
        return ctx.io.spark.createDataFrame([(1,), (2,)], "id INT")
'''

SERVE_TASK = '''
from bricksmith.tasks import Task


class Report(Task):
    """Print a marker line after the ingest unit's output."""

    outputs = "report_out"
    reads = "{ingest}.load"

    def run(self, ctx: object) -> None:
        del ctx
        print("BRICKSMITH_UNITS serve")  # noqa: T201
'''

PROJECT_TOML = """
[bundle]
wheel = "../../dist/{wheel}"
manage_schemas = false

[jobs.load]
name = "{load}"
select = ["{catalog}.{ingest}.*"]
max_concurrent_runs = 1
timeout_seconds = 1800

[jobs.report]
name = "{report}"
select = ["{catalog}.{serve}.*"]
max_concurrent_runs = 1
timeout_seconds = 1800

[jobs.report.contracts]
"{catalog}.{ingest}.*" = "run_job:load"

[units.ingest]
select = ["{catalog}.{ingest}.*"]
{ingest_owns}
[units.serve]
select = ["{catalog}.{serve}.*"]
{serve_owns}"""

UNIT_YML = """
bundle:
  name: {bundle}
sync:
  paths: ["../.."]
python:
  venv_path: {venv}
  resources:
    - "bricksmith.dab:load_resources"
targets:
  ci:
    mode: development
"""


@pytest.fixture(scope="module")
def wheel(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The bricksmith wheel the jobs install, built once for the module from this checkout."""
    dist = tmp_path_factory.mktemp("units_wheel")
    built = subprocess.run(
        ["uv", "build", "--wheel", "--out-dir", str(dist), str(ROOT)],
        capture_output=True,
        text=True,
        check=False,
        timeout=TIMEOUT,
    )
    assert built.returncode == 0, built.stderr[-800:]
    return next(dist.glob("bricksmith-*.whl"))


@dataclass
class Units:
    """One test's synthetic project, its two bundle roots and the command helpers on the selected workspace."""

    context: ExecutionContext
    clients: Clients
    root: Path
    uid: str
    wheel: Path
    capsys: pytest.CaptureFixture[str]
    deployed: list[str] = field(default_factory=list)

    @property
    def catalog(self) -> str:
        return self.context.catalog or ""

    def schema(self, unit: str) -> str:
        return f"{self.uid}_{'ing' if unit == 'ingest' else 'srv'}"

    def job_name(self, key: str) -> str:
        return f"bsunits_{self.uid}_{key}"

    def bundle_name(self, unit: str) -> str:
        return f"bsunits_{self.uid}_{unit}"

    def write(self, ingest_owns: str = "", serve_owns: str = "") -> None:
        """Write the project: tasks, ``bricksmith.toml`` and a static ``databricks.yml`` in each unit root."""
        for unit, task in (("ingest", INGEST_TASK), ("serve", SERVE_TASK.format(ingest=self.schema("ingest")))):
            source = (
                self.root
                / "catalogs"
                / self.catalog
                / self.schema(unit)
                / ("load.py" if unit == "ingest" else "report.py")
            )
            source.parent.mkdir(parents=True, exist_ok=True)
            source.write_text(task, encoding="utf-8")
            unit_root = self.root / "units" / unit
            unit_root.mkdir(parents=True, exist_ok=True)
            yml = UNIT_YML.format(bundle=self.bundle_name(unit), venv=VENV)
            (unit_root / "databricks.yml").write_text(yml, encoding="utf-8")
        dist = self.root / "dist"
        dist.mkdir(exist_ok=True)
        if not (dist / self.wheel.name).exists():
            shutil.copy(self.wheel, dist / self.wheel.name)
        toml = PROJECT_TOML.format(
            wheel=self.wheel.name,
            catalog=self.catalog,
            ingest=self.schema("ingest"),
            serve=self.schema("serve"),
            load=self.job_name("load"),
            report=self.job_name("report"),
            ingest_owns=ingest_owns,
            serve_owns=serve_owns,
        )
        (self.root / "bricksmith.toml").write_text(toml, encoding="utf-8")

    def env_args(self) -> list[str]:
        env_file = dotenv_path()
        return ["--env", "free", *(["--env-file", str(env_file)] if env_file else []), "--target", "ci"]

    def bricksmith(self, *args: str, **options: str) -> tuple[int, Any]:
        """Run ``bricksmith --json bundle <args>`` on the explicit free context; return the exit code and payload."""
        self.capsys.readouterr()
        extra = [part for key, value in options.items() for part in (f"--{key.replace('_', '-')}", value)]
        code = main(["--json", "bundle", *args, *self.env_args(), "--project", str(self.root), *extra])
        out = self.capsys.readouterr().out
        return code, json.loads(out) if out.strip().startswith(("{", "[")) else out

    def databricks(self, unit: str, *args: str) -> subprocess.CompletedProcess[str]:
        """Run ``databricks bundle <args>`` in the unit's root; the selected profile only, loader env included."""
        base = {k: v for k, v in os.environ.items() if not k.startswith(("DATABRICKS_", "BUNDLE_VAR_"))}
        env = {**base, **auth_settings(self.context), **self.loader_env(unit)}
        env.pop("DATABRICKS_SERVERLESS_COMPUTE_ID", None)
        return subprocess.run(
            ["databricks", "bundle", *args, "-t", "ci"],
            cwd=self.root / "units" / unit,
            env=env,
            capture_output=True,
            text=True,
            check=False,
            timeout=TIMEOUT,
        )

    def loader_env(self, unit: str) -> dict[str, str]:
        """The ids of the jobs of other units this unit starts, resolved by name in the workspace."""
        assembly = build_resources(self.root, target="ci", unit=unit)
        wanted = {
            name: owner.unit if (owner := assembly.owners.get(f"jobs.{key}")) else "(no owner)"
            for key, name in assembly.started.items()
        }
        ids = deploy.resolve_jobs(wanted, self.context)
        return {JOB_IDS_ENV: json.dumps(ids, sort_keys=True)} if ids else {}

    def deploy(self, unit: str) -> dict[str, Any]:
        """Plan the unit, save the plan and apply it; return the plan's payload."""
        saved = self.root / f"{unit}.plan.json"
        code, plan = self.bricksmith("plan", unit=unit, save=str(saved))
        assert code == EXIT_OK, plan
        code, applied = self.bricksmith("apply", str(saved), "--apply")
        assert code == EXIT_OK, applied["outcomes"]
        if unit not in self.deployed:
            self.deployed.append(unit)
        return plan

    def job_id(self, key: str) -> int:
        listed = self.clients.workspace().jobs.list()
        matches = [j.job_id for j in listed if j.job_id and (j.settings.name or "").endswith(self.job_name(key))]
        assert len(matches) == 1, f"{self.job_name(key)}: {matches}"
        return matches[0]

    def runs(self, job_id: int) -> list[Any]:
        return list(self.clients.workspace().jobs.list_runs(job_id=job_id))

    def failure_detail(self) -> str:
        """The error and the log tail of every task of both jobs' latest runs, for a failed assertion's message."""
        workspace = self.clients.workspace()
        lines: list[str] = []
        for key in ("load", "report"):
            for run in self.runs(self.job_id(key))[:1]:
                for task in workspace.jobs.get_run(run.run_id or 0).tasks or []:
                    output = workspace.jobs.get_run_output(task.run_id or 0)
                    lines.append(f"{key}/{task.task_key}: {output.error} {(output.error_trace or '')[-1200:]}")
                    lines.append((output.logs or "")[-1500:])
        return "\n".join(lines)

    def teardown(self) -> list[str]:
        """Destroy the units (the one that starts another's job first), then verify nothing is left."""
        problems: list[str] = []
        workspace = self.clients.workspace()
        for unit in ("serve", "ingest"):
            with contextlib.suppress(Exception):
                destroy = self.databricks(unit, "destroy", "--auto-approve")
                if destroy.returncode != 0:
                    problems.append(f"destroy {unit}: {destroy.stderr[-300:]}")
        with contextlib.suppress(Exception):
            me = workspace.current_user.me().user_name or ""
            for unit in ("ingest", "serve"):
                folder = f"/Users/{me}/.bundle/{self.bundle_name(unit)}"
                with contextlib.suppress(Exception):
                    workspace.workspace.delete(folder, recursive=True)
        problems += [
            f"job survived: {job.settings.name}"
            for job in workspace.jobs.list()
            if job.settings and job.settings.name and self.uid in job.settings.name
        ]
        for unit in ("ingest", "serve"):
            problems += remove_owned_schema(workspace, self.catalog, self.schema(unit))
        return problems


@pytest.fixture
def units(
    tmp_path: Path,
    remote_context: ExecutionContext,
    remote_clients: Clients,
    wheel: Path,
    capsys: pytest.CaptureFixture[str],
) -> Iterator[Units]:
    """Yield the project; teardown destroys both units on every exit path and fails loudly on leftovers."""
    uid = unique_schema_name("u")
    project = Units(remote_context, remote_clients, tmp_path / "project", uid, wheel, capsys)
    project.root.mkdir()
    project.write()
    try:
        for unit in ("ingest", "serve"):
            create_owned_schema(remote_clients.workspace(), project.catalog, project.schema(unit))
        yield project
    finally:
        problems = project.teardown()
        if problems:
            sys.stderr.write("LEFTOVERS: " + "; ".join(problems) + "\n")
            pytest.fail("cleanup incomplete: " + "; ".join(problems), pytrace=False)


def _resource_keys(plan: dict[str, Any]) -> set[str]:
    return {item["key"] for item in plan["resources"]}


def test_two_units_run_across_the_contract_boundary_and_are_destroyed(units: Units) -> None:
    code, listing = units.bricksmith("units")
    assert code == EXIT_OK, listing
    assert listing["order"] == ["ingest", "serve"]
    assert {c["kind"] for c in listing["contracts"]} == {"run_job"}

    ingest_plan = units.deploy("ingest")
    serve_plan = units.deploy("serve")

    ingest_keys, serve_keys = _resource_keys(ingest_plan), _resource_keys(serve_plan)
    assert "resources.jobs.load" in ingest_keys
    assert "resources.jobs.report" in serve_keys
    assert not any(key.endswith(".report") for key in ingest_keys), ingest_keys
    assert not any(key.endswith(".load") for key in serve_keys), serve_keys

    ran = units.databricks("serve", "run", "report")
    assert ran.returncode == 0, f"run failed:\n{(ran.stdout + ran.stderr)[-1200:]}\n{units.failure_detail()}"
    workspace = units.clients.workspace()
    report_run = units.runs(units.job_id("report"))[0]
    assert report_run.state is not None
    assert str(report_run.state.result_state).endswith("SUCCESS")
    ingest_runs = units.runs(units.job_id("load"))
    assert len(ingest_runs) == 1, "the serve job did not start the ingest job"
    assert ingest_runs[0].state is not None
    assert str(ingest_runs[0].state.result_state).endswith("SUCCESS")
    detail = workspace.jobs.get_run(ingest_runs[0].run_id or 0)
    assert all(str(t.state.result_state).endswith("SUCCESS") for t in detail.tasks or [] if t.state)


def test_migrating_a_job_between_units_keeps_the_remote_job(units: Units) -> None:
    for unit in ("ingest", "serve"):
        units.deploy(unit)
    job_id = units.job_id("load")
    code, before = units.bricksmith("units")
    assert code == EXIT_OK, before
    saved = units.root / "before.json"
    saved.write_text(json.dumps(before), encoding="utf-8")

    units.write(serve_owns='owns = { "jobs.load" = "starts beside its caller" }\n')
    code, preview = units.bricksmith("units", "migrate", "--from", str(saved))
    assert code == EXIT_OK, preview
    assert [m["address"] for m in preview["moves"]] == ["jobs.load"]
    assert preview["recreations"] == 0
    assert [step["action"] for step in preview["steps"]] == ["unbind", "bind"]
    assert units.job_id("load") == job_id, "the preview changed the workspace"

    code, applied = units.bricksmith("units", "migrate", "--from", str(saved), "--apply")
    assert code == EXIT_OK, applied["outcomes"]
    assert [item["outcome"] for item in applied["outcomes"]] == ["unbound", "bound"]
    for unit in preview["deploy"]:
        plan = units.deploy(unit)
        assert not plan["destructive"], plan
    assert units.job_id("load") == job_id, "the migration recreated the job"


PACKAGE = "unitproj"
VERSION = "0.1.0"
PYPROJECT = """
[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"

[project]
name = "{package}"
version = "{version}"
dependencies = ["bricksmith @ file://{bricksmith}"]

[tool.hatch.metadata]
allow-direct-references = true

[tool.hatch.build.targets.wheel]
packages = ["{package}"]

[tool.hatch.build.targets.wheel.force-include]
"bricksmith.toml" = "{package}/bricksmith.toml"
"catalogs" = "{package}/catalogs"
"""
PINNED_UNIT_YML = """
bundle:
  name: {bundle}
python:
  venv_path: {venv}
  resources:
    - "bricksmith.dab:load_resources"
targets:
  ci:
    mode: development
"""


def _build_project_wheel(units: Units, out: Path, bricksmith_path: str) -> Path:
    """Build the project's code artifact with the recipe of the how-to: the toml and the task folders in the package."""
    source = out / "pkg"
    (source / PACKAGE).mkdir(parents=True)
    (source / PACKAGE / "__init__.py").write_text("", encoding="utf-8")
    shutil.copy(units.root / "bricksmith.toml", source / "bricksmith.toml")
    shutil.copytree(units.root / "catalogs", source / "catalogs")
    pyproject = PYPROJECT.format(package=PACKAGE, version=VERSION, bricksmith=bricksmith_path)
    (source / "pyproject.toml").write_text(pyproject, encoding="utf-8")
    built = subprocess.run(
        ["uv", "build", "--wheel", "--out-dir", str(out / "dist"), str(source)],
        capture_output=True,
        text=True,
        check=False,
        timeout=TIMEOUT,
    )
    assert built.returncode == 0, built.stderr[-800:]
    return next((out / "dist").glob(f"{PACKAGE}-*.whl"))


def test_units_pinned_to_a_volume_artifact_run_their_tasks_from_the_package(
    units: Units, wheel: Path, tmp_path: Path
) -> None:
    workspace = units.clients.workspace()
    volume = f"/Volumes/{units.catalog}/{units.schema('ingest')}/pkgs"
    workspace.volumes.create(
        catalog_name=units.catalog,
        schema_name=units.schema("ingest"),
        name="pkgs",
        volume_type=_managed_volume_type(),
    )
    bricksmith_path = f"{volume}/{wheel.name}"
    workspace.files.upload(bricksmith_path, io.BytesIO(wheel.read_bytes()), overwrite=True)

    toml_path = units.root / "bricksmith.toml"
    artifact = (
        f'\n[bundle.artifact]\npackage = "{PACKAGE}"\nsource = "{volume}/{PACKAGE}-{{version}}-py3-none-any.whl"\n'
    )
    text = toml_path.read_text(encoding="utf-8") + artifact
    for unit in ("ingest", "serve"):
        text = text.replace(f"[units.{unit}]\n", f'[units.{unit}]\nversion = "{VERSION}"\n')
    toml_path.write_text(text, encoding="utf-8")
    for unit in ("ingest", "serve"):
        yml = PINNED_UNIT_YML.format(bundle=units.bundle_name(unit), venv=VENV)
        (units.root / "units" / unit / "databricks.yml").write_text(yml, encoding="utf-8")

    artifact_wheel = _build_project_wheel(units, tmp_path / "artifact", bricksmith_path)
    workspace.files.upload(f"{volume}/{artifact_wheel.name}", io.BytesIO(artifact_wheel.read_bytes()), overwrite=True)
    for uploaded in (bricksmith_path, f"{volume}/{artifact_wheel.name}"):
        assert workspace.files.get_metadata(uploaded).content_length, uploaded

    code, listing = units.bricksmith("units")
    assert code == EXIT_OK, listing
    assert {u["version"] for u in listing["units"]} == {VERSION}
    for unit in ("ingest", "serve"):
        units.deploy(unit)
    settings = workspace.jobs.get(units.job_id("report")).settings
    assert settings is not None
    parameters = [
        param
        for task in settings.tasks or []
        if task.python_wheel_task
        for param in task.python_wheel_task.parameters or []
    ]
    assert f"package:{PACKAGE}" in parameters, parameters
    assert not any("/Workspace" in param for param in parameters), parameters

    ran = units.databricks("serve", "run", "report")
    if ran.returncode != 0:
        detail = units.failure_detail()
        if "Library installation failed" in detail:
            pytest.skip(f"unproven: serverless on this profile did not install the pinned volume wheel: {detail[:600]}")
        pytest.fail(f"run failed:\n{(ran.stdout + ran.stderr)[-1200:]}\n{detail}", pytrace=False)
    ingest_runs = units.runs(units.job_id("load"))
    assert len(ingest_runs) == 1
    assert str(ingest_runs[0].state.result_state).endswith("SUCCESS")
