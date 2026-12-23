"""A rendered template project installs the built wheel and plans offline (slow; builds the package)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
from verify_dist import venv_executable

ROOT = Path(__file__).resolve().parents[2]
TEMPLATE = ROOT / "template"
COPIER = shutil.which("copier") or ""
UV = shutil.which("uv") or ""

pytestmark = [
    pytest.mark.slow,
    pytest.mark.skipif(not (COPIER and UV), reason="copier and uv are needed to render and install"),
]


def _run(command: list[str], cwd: Path, *, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(command, cwd=cwd, capture_output=True, text=True, check=False, env=env)
    assert result.returncode == 0, f"{' '.join(command)}\n{result.stdout}\n{result.stderr}"
    return result


def test_a_rendered_project_installs_the_built_wheel_and_plans_offline(tmp_path: Path) -> None:
    template = tmp_path / "template"
    shutil.copytree(TEMPLATE, template)
    _run(["git", "init", "-q"], template)
    _run(["git", "add", "-A"], template)
    _run(["git", "-c", "user.name=test", "-c", "user.email=test@example.com", "commit", "-qm", "v1"], template)
    _run(["git", "tag", "v1"], template)

    wheels = tmp_path / "wheels"
    _run([UV, "build", "--wheel", "--out-dir", str(wheels)], ROOT)
    wheel = next(wheels.glob("bricksmith-*.whl"))

    project = tmp_path / "project"
    _run([COPIER, "copy", "--defaults", "--vcs-ref", "v1", str(template), str(project)], tmp_path)
    (project / "dist").mkdir()
    shutil.copy(wheel, project / "dist" / wheel.name)

    env = {key: value for key, value in os.environ.items() if key != "VIRTUAL_ENV"}
    env["UV_PROJECT_ENVIRONMENT"] = str(tmp_path / "venv")
    # The wheel is installed apart with --no-cache: uv keys a local archive by its path, so caching it would leave
    # one more copy of bricksmith in the person's cache on each run. Its dependencies stay cached.
    _run([UV, "sync", "--find-links", str(wheels), "--no-install-package", "bricksmith"], project, env=env)
    python = str(venv_executable(tmp_path / "venv", "python"))
    _run([UV, "pip", "install", "--no-cache", "--no-deps", "--python", python, str(wheel)], project, env=env)
    _run([UV, "pip", "check", "--python", python], project, env=env)

    def bricksmith(*args: str) -> subprocess.CompletedProcess[str]:
        return _run([UV, "run", "--no-sync", "bricksmith", *args], project, env=env)

    assert "customer_spend" in bricksmith("tasks", "list").stdout
    bricksmith("run", "plan")
    bricksmith("bundle", "validate")
    resources = json.loads(bricksmith("bundle", "resources", "--json").stdout)
    assert "example" in json.dumps(resources)
