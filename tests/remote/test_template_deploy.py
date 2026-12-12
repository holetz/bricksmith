"""Render the template, deploy the rendered project, run its job once and destroy it, on the selected profile."""

from __future__ import annotations

import os
import shutil
import subprocess
import uuid
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from bricksmith.env import auth_settings

if TYPE_CHECKING:
    from collections.abc import Iterator

    from bricksmith.context import ExecutionContext

ROOT = Path(__file__).resolve().parents[2]
TARGET = "dev"
TIMEOUT = 900
INACTIVE = "has been cancelled or is not active"
GIT = ["git", "-c", "user.name=test", "-c", "user.email=test@example.com"]


def _run(command: list[str], cwd: Path, env: dict[str, str], *, check: bool = True) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(command, cwd=cwd, env=env, capture_output=True, text=True, check=False, timeout=TIMEOUT)
    if check:
        assert result.returncode == 0, (
            f"{' '.join(command[:4])} failed:\n{result.stdout[-800:]}\n{result.stderr[-1500:]}"
        )
    return result


@pytest.fixture
def rendered(
    remote_context: ExecutionContext, tmp_path: Path
) -> Iterator[tuple[Path, dict[str, str], dict[str, bool]]]:
    """A project rendered with a unique name and schema and a built wheel; destroyed on every exit path."""
    copier, uv = shutil.which("copier"), shutil.which("uv")
    if copier is None or uv is None or not remote_context.catalog or not remote_context.profile:
        pytest.skip("not run: needs copier, uv and an explicit profile and catalog in the selected context")
    base = {k: v for k, v in os.environ.items() if not k.startswith("DATABRICKS_") and k != "VIRTUAL_ENV"}
    env = {**base, **auth_settings(remote_context)}
    env.pop("DATABRICKS_SERVERLESS_COMPUTE_ID", None)

    template = tmp_path / "template"
    shutil.copytree(ROOT / "template", template)
    _run([*GIT, "init", "-q"], template, base)
    _run([*GIT, "add", "-A"], template, base)
    _run([*GIT, "commit", "-qm", "v1"], template, base)
    _run([*GIT, "tag", "v1"], template, base)
    wheels = tmp_path / "wheels"
    _run([uv, "build", "--wheel", "--out-dir", str(wheels)], ROOT, base)

    suffix = uuid.uuid4().hex[:8]
    project = tmp_path / "project"
    answers = [
        f"project_name=tpl-deploy-{suffix}",
        f"logical_catalog={remote_context.catalog}",
        f"logical_schema=tpl_{suffix}",
    ]
    command = [copier, "copy", "--defaults", "--vcs-ref", "v1"]
    _run([*command, *(arg for a in answers for arg in ("-d", a)), str(template), str(project)], tmp_path, base)
    (project / "dist").mkdir()
    shutil.copy(next(wheels.glob("bricksmith-*.whl")), project / "dist")
    _run([uv, "sync", "--find-links", str(wheels)], project, base)
    _run([*GIT, "init", "-q"], project, base)
    _run([*GIT, "add", "-A"], project, base)
    _run([*GIT, "commit", "-qm", "render"], project, base)
    state = {"applied": False}
    try:
        yield project, env, state
    finally:
        destroy = _run(["databricks", "bundle", "destroy", "--auto-approve", "-t", TARGET], project, env, check=False)
        assert destroy.returncode == 0 or not state["applied"], f"destroy failed:\n{destroy.stderr[-800:]}"


def test_a_rendered_project_deploys_runs_its_job_once_and_is_destroyed(
    rendered: tuple[Path, dict[str, str], dict[str, bool]], remote_context: ExecutionContext
) -> None:
    project, env, state = rendered
    uv = shutil.which("uv") or "uv"
    bricksmith = [uv, "run", "--no-sync", "bricksmith", "--profile", remote_context.profile or "", "--target", TARGET]
    plan = project.parent / "deploy-plan.json"
    _run([*bricksmith, "bundle", "plan", "--save", str(plan)], project, env)
    state["applied"] = True
    applied = _run([*bricksmith, "bundle", "apply", str(plan), "--apply"], project, env, check=False)
    if applied.returncode != 0:
        # bricksmith reports the CLI's last line only; the platform's own answer says why the deploy stopped.
        cause = _run(["databricks", "bundle", "deploy", "-t", TARGET], project, env, check=False)
        if INACTIVE in cause.stdout + cause.stderr:
            pytest.skip("not run: the workspace organization is not active, so the platform refuses to create the job")
    assert applied.returncode == 0, f"apply failed:\n{applied.stdout[-800:]}\n{applied.stderr[-1500:]}"
    run = _run(["databricks", "bundle", "run", "example", "-t", TARGET], project, env)
    assert "TERMINATED" in run.stdout + run.stderr or "SUCCESS" in run.stdout + run.stderr
