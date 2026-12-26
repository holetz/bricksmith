"""The repository gate brings the environment to the lock before any check.

The script and `uv sync` are real, over a throwaway offline project whose dependencies are two local wheels; a shim
answers every other `uv` command, so no lint or test runs inside the test.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import zipfile
from dataclasses import dataclass
from pathlib import Path

import pytest

UV = shutil.which("uv")
pytestmark = [
    pytest.mark.contract,
    pytest.mark.skipif(UV is None or shutil.which("sh") is None, reason="needs sh and uv"),
]

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "verify_repo.sh"
VARIABLE = "BRICKSMITH_VERIFY_REMOTE"

PYPROJECT = """[project]
name = "gate-sandbox"
version = "0"
requires-python = ">=3.12"

[dependency-groups]
dev = ["pinned"]
remote = ["heavy"]

[tool.uv]
package = false

[tool.uv.sources]
pinned = { path = "wheels/pinned-2.0-py3-none-any.whl" }
heavy = { path = "wheels/heavy-1.0-py3-none-any.whl" }
"""


def _wheel(folder: Path, name: str, version: str) -> Path:
    path = folder / f"{name}-{version}-py3-none-any.whl"
    info = f"{name}-{version}.dist-info"
    files = {
        f"{name}.py": "",
        f"{info}/METADATA": f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n",
        f"{info}/WHEEL": "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
    }
    record = "".join(f"{file},,\n" for file in [*files, f"{info}/RECORD"])
    with zipfile.ZipFile(path, "w") as wheel:
        for file, content in {**files, f"{info}/RECORD": record}.items():
            wheel.writestr(file, content)
    return path


@dataclass(frozen=True)
class Sandbox:
    root: Path
    env: dict[str, str]

    def uv(self, *args: str) -> None:
        subprocess.run([str(UV), *args], cwd=self.root, env=self.env, capture_output=True, check=True)

    def installed(self) -> set[str]:
        return {
            path.name.removesuffix(".dist-info") for path in self.root.glob(".venv/lib/*/site-packages/*.dist-info")
        }

    def gate(self, value: str | None = None) -> tuple[int, str, list[str]]:
        log = self.root / "uv.log"
        log.write_text("", encoding="utf-8")
        env = dict(self.env) if value is None else {**self.env, VARIABLE: value}
        env["PATH"] = f"{self.root / 'bin'}{os.pathsep}{env['PATH']}"
        done = subprocess.run(
            ["sh", str(self.root / "scripts" / "verify_repo.sh")], env=env, capture_output=True, text=True, check=False
        )
        return done.returncode, done.stderr, log.read_text(encoding="utf-8").splitlines()


@pytest.fixture
def gate_sandbox(tmp_path: Path) -> Sandbox:
    """A locked project whose environment an earlier `--group remote` run and an older package left behind."""
    for folder in ("wheels", "scripts", "bin"):
        (tmp_path / folder).mkdir()
    old = _wheel(tmp_path / "wheels", "pinned", "1.0")
    _wheel(tmp_path / "wheels", "pinned", "2.0")
    _wheel(tmp_path / "wheels", "heavy", "1.0")
    (tmp_path / "pyproject.toml").write_text(PYPROJECT, encoding="utf-8")
    shutil.copy(SCRIPT, tmp_path / "scripts" / "verify_repo.sh")
    shim = tmp_path / "bin" / "uv"
    shim.write_text(f'#!/bin/sh\necho "$*" >> "{tmp_path}/uv.log"\n[ "$1" != sync ] || exec "{UV}" "$@"\n', "utf-8")
    shim.chmod(0o755)
    env = {key: value for key, value in os.environ.items() if not key.startswith("UV_")}
    env.pop("VIRTUAL_ENV", None)
    env.pop(VARIABLE, None)
    env |= {
        "UV_OFFLINE": "1",
        "UV_CACHE_DIR": str(tmp_path / "cache"),
        "UV_PYTHON": sys.executable,
        "UV_PYTHON_DOWNLOADS": "never",
        "BRICKSMITH_SKIP_BROWSER_TESTS": "1",
    }
    sandbox = Sandbox(tmp_path, env)
    sandbox.uv("lock")
    sandbox.uv("sync", "--locked", "--group", "remote")
    sandbox.uv("pip", "install", "--python", ".venv", str(old))
    assert sandbox.installed() == {"pinned-1.0", "heavy-1.0"}
    return sandbox


@pytest.mark.parametrize("value", [None, "", "0"])
def test_the_gate_syncs_exactly_without_the_remote_group(gate_sandbox: Sandbox, value: str | None) -> None:
    code, stderr, commands = gate_sandbox.gate(value)
    assert code == 0, stderr
    assert gate_sandbox.installed() == {"pinned-2.0"}
    assert commands[0] == "sync --locked"
    assert commands[-1] == "run pytest"
    assert "without the remote group" in stderr


def test_the_variable_keeps_the_remote_group_at_the_locked_versions(gate_sandbox: Sandbox) -> None:
    code, stderr, commands = gate_sandbox.gate("1")
    assert code == 0, stderr
    assert gate_sandbox.installed() == {"pinned-2.0", "heavy-1.0"}
    assert commands[0] == "sync --locked --group remote"
    assert "with the remote group" in stderr


def test_a_wrong_value_fails_the_gate_without_repeating_it(gate_sandbox: Sandbox) -> None:
    code, stderr, commands = gate_sandbox.gate("token-s3cret")
    assert code == 2
    assert commands == []
    assert VARIABLE in stderr
    assert "s3cret" not in stderr


def test_a_lock_behind_pyproject_fails_the_gate_before_any_check(gate_sandbox: Sandbox) -> None:
    pyproject = gate_sandbox.root / "pyproject.toml"
    pyproject.write_text(PYPROJECT.replace('dev = ["pinned"]', 'dev = ["pinned", "heavy"]'), encoding="utf-8")
    code, stderr, commands = gate_sandbox.gate()
    assert code != 0
    assert commands == ["sync --locked"]
    assert "needs to be updated" in stderr
    assert "--locked" in stderr
