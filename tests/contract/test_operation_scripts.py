"""The operation scripts share one repository root, and the kernel build fails clearly and copies what sbt built."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import bootstrap
import build_kernel
import lowest_check
import pytest

REPO = Path(__file__).resolve().parents[2]


def test_bootstrap_resolves_the_repository_root() -> None:
    assert bootstrap.ROOT == REPO
    assert (bootstrap.ROOT / "pyproject.toml").is_file()
    assert build_kernel.ROOT is bootstrap.ROOT


def test_build_kernel_refuses_without_sbt(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SBT", raising=False)
    monkeypatch.setattr(build_kernel.shutil, "which", lambda _name: None)
    with pytest.raises(SystemExit, match="sbt is not on PATH"):
        build_kernel.main([])


def _fake_tree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, build: bool) -> list[list[str]]:
    project = tmp_path / "jvm"
    built = project / "target" / "bricksmith-kernel.jar"
    built.parent.mkdir(parents=True)
    monkeypatch.setattr(build_kernel, "ROOT", tmp_path)
    monkeypatch.setattr(build_kernel, "PROJECT", project)
    monkeypatch.setattr(build_kernel, "BUILT", built)
    monkeypatch.setattr(build_kernel, "PACKAGED", tmp_path / "src" / "_jars" / "bricksmith-kernel.jar")
    monkeypatch.setenv("SBT", "sbt-launcher")
    calls: list[list[str]] = []

    def run(command: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:  # noqa: ANN401
        calls.append(command)
        if build:
            built.write_bytes(b"jar")
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(build_kernel.subprocess, "run", run)
    return calls


def test_build_kernel_copies_the_built_jar(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    calls = _fake_tree(tmp_path, monkeypatch, build=True)
    assert build_kernel.main(["--skip-tests"]) == 0
    assert calls == [["sbt-launcher", "-batch", "package"]]
    assert (tmp_path / "src" / "_jars" / "bricksmith-kernel.jar").read_bytes() == b"jar"
    assert "kernel JAR: src/_jars/bricksmith-kernel.jar (3 bytes)" in capsys.readouterr().out


def test_build_kernel_refuses_when_sbt_leaves_no_jar(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _fake_tree(tmp_path, monkeypatch, build=False)
    with pytest.raises(SystemExit, match="is missing"):
        build_kernel.main([])
    assert calls == [["sbt-launcher", "-batch", "test", "package"]]


def test_lowest_check_resolves_the_lowest_direct_versions_with_every_extra() -> None:
    command = lowest_check.command([])
    assert command[:7] == [
        "uv",
        "run",
        "--isolated",
        "--no-project",
        "--resolution",
        "lowest-direct",
        "--with-editable",
    ]
    assert command[-1] == "tests/unit"
    withs = {command[i + 1] for i, arg in enumerate(command) if arg == "--with"}
    assert set(lowest_check.TEST_TOOLS) <= withs
    assert all(">=" in tool for tool in lowest_check.TEST_TOOLS)
    # Every extra's and remote-only requirement is a direct one, so its floor is what gets resolved.
    assert {"databricks-sdk>=0.171", "databricks-connect>=17.3,<20", "mlflow>=3.18"} <= withs
    assert all(">=" in requirement for requirement in lowest_check.declared_requirements())
    # The lock's higher Connect floor in the remote group does not replace the spark extra's.
    assert "databricks-connect>=18.3.9,<20" not in withs


def test_lowest_check_keeps_the_extras_floor_and_the_remote_only_packages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "pyproject.toml").write_text(
        '[project.optional-dependencies]\nspark = ["shared[extra]>=1"]\n'
        '[dependency-groups]\nremote = ["shared>=2", "only>=3"]\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(lowest_check, "ROOT", tmp_path)
    assert lowest_check.declared_requirements() == ["shared[extra]>=1", "only>=3"]


def test_lowest_check_runs_in_the_repository_and_returns_the_exit_code(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    def run(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:  # noqa: ANN401
        seen.update(command=command, cwd=kwargs["cwd"])
        return subprocess.CompletedProcess(command, 3)

    monkeypatch.setattr(lowest_check.subprocess, "run", run)
    assert lowest_check.main(["tests/unit/core"]) == 3
    assert seen["command"][-1] == "tests/unit/core"
    assert seen["cwd"] == REPO


def test_lowest_check_is_registered_and_routed() -> None:
    registry = (REPO / "scripts" / "registry.md").read_text(encoding="utf-8")
    justfile = (REPO / "justfile").read_text(encoding="utf-8")
    assert "| `lowest_check.py` | `lowest-check` | active |" in registry
    assert "python3 scripts/lowest_check.py" in justfile


def test_release_rehearsal_is_registered_and_routed() -> None:
    registry = (REPO / "scripts" / "registry.md").read_text(encoding="utf-8")
    justfile = (REPO / "justfile").read_text(encoding="utf-8")
    assert "| `release.py` | `release-rehearse` | active |" in registry
    assert "python3 scripts/release.py rehearse {{version}}" in justfile
