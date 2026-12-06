"""Saved models carry only their own requirements, never the lock file and manifest of the working directory."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.mlops.adapter import UV_PROJECT_SWITCHES, contract_of, get_adapter, isolated_model_environment
from tests.unit.mlops.test_logit_adapter import SPEC, synthetic_rows

if TYPE_CHECKING:
    from pathlib import Path

pytest.importorskip("numpy")
pytest.importorskip("pandas")
pytest.importorskip("mlflow")

FEATURES = contract_of(SPEC)
PROJECT_FILES = ("uv.lock", "pyproject.toml", ".python-version")


@pytest.fixture
def uv_project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Run from a synthetic uv project, with MLflow's uv switches in their default (unset) state."""
    project = tmp_path / "project"
    project.mkdir()
    (project / "pyproject.toml").write_text('[project]\nname = "synthetic-project"\nversion = "0.0.1"\n')
    (project / "uv.lock").write_text('version = 1\nrequires-python = ">=3.12"\n')
    (project / ".python-version").write_text("3.12\n")
    monkeypatch.chdir(project)
    for name in UV_PROJECT_SWITCHES:
        monkeypatch.delenv(name, raising=False)
    return tmp_path


@pytest.fixture(scope="module")
def rows() -> list[dict[str, Any]]:
    return [r for r in synthetic_rows(400) if r["split"] == "train"]


def saved_files(root: Path) -> set[str]:
    return {p.name for p in root.rglob("*")}


@pytest.mark.parametrize("adapter_name", ["logit", "sklearn"])
def test_a_saved_model_holds_no_project_lock_or_manifest(
    adapter_name: str, uv_project: Path, rows: list[dict[str, Any]]
) -> None:
    if adapter_name == "sklearn":
        pytest.importorskip("sklearn")
    adapter = get_adapter(adapter_name)
    target = uv_project / "model"
    adapter.save(adapter.train(SPEC, rows, {}), target, FEATURES, rows)
    files = saved_files(target)
    assert "MLmodel" in files
    assert files.isdisjoint(PROJECT_FILES)
    assert "synthetic-project" not in (target / "requirements.txt").read_text(encoding="utf-8")
    assert all(name not in os.environ for name in UV_PROJECT_SWITCHES)


def test_the_switches_are_off_during_a_save_and_restored_after(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MLFLOW_UV_AUTO_DETECT", "true")
    monkeypatch.delenv("MLFLOW_LOG_UV_FILES", raising=False)
    with isolated_model_environment():
        assert {os.environ[name] for name in UV_PROJECT_SWITCHES} == {"false"}
    assert os.environ["MLFLOW_UV_AUTO_DETECT"] == "true"
    assert "MLFLOW_LOG_UV_FILES" not in os.environ


def test_the_switches_are_restored_when_the_save_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MLFLOW_LOG_UV_FILES", "1")
    monkeypatch.delenv("MLFLOW_UV_AUTO_DETECT", raising=False)
    with pytest.raises(RuntimeError, match="save failed"), isolated_model_environment():
        raise RuntimeError("save failed")  # noqa: EM101, TRY003 - a synthetic failure inside the scope
    assert os.environ["MLFLOW_LOG_UV_FILES"] == "1"
    assert "MLFLOW_UV_AUTO_DETECT" not in os.environ
