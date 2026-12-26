"""All capabilities are importable from a single installed library."""

from __future__ import annotations

import importlib
import tomllib
from importlib.metadata import distribution
from pathlib import Path

import pytest


@pytest.mark.parametrize("capability", ["dab", "registry", "mlops", "monitor"])
def test_capability_resolves_inside_library(capability: str) -> None:
    package = importlib.import_module("bricksmith")
    module = importlib.import_module(f"bricksmith.{capability}")
    assert package.__file__ is not None
    assert module.__file__ is not None
    assert Path(module.__file__).is_relative_to(Path(package.__file__).parent)


def test_installed_distribution_remains_private() -> None:
    metadata = distribution("bricksmith").metadata
    assert "Private :: Do Not Upload" in metadata.get_all("Classifier", [])


def _extras() -> dict[str, list[str]]:
    data = tomllib.loads((Path(__file__).resolve().parents[2] / "pyproject.toml").read_text(encoding="utf-8"))
    return data["project"]["optional-dependencies"]


def test_every_extra_requirement_carries_a_lower_bound() -> None:
    unbounded = [
        f"{extra}: {requirement}"
        for extra, requirements in _extras().items()
        for requirement in requirements
        if ">=" not in requirement and "==" not in requirement
    ]
    assert unbounded == []


def test_remote_group_floors_connect_above_the_spark_extra() -> None:
    root = tomllib.loads((Path(__file__).resolve().parents[2] / "pyproject.toml").read_text(encoding="utf-8"))
    remote = [r for r in root["dependency-groups"]["remote"] if r.startswith("databricks-connect")]
    spark = [r for r in _extras()["spark"] if r.startswith("databricks-connect")]
    # Users keep the wider range; the lock's floor stops an update from downgrading Connect to reach pandas 3.
    assert spark == ["databricks-connect>=17.3,<20"]
    assert remote == ["databricks-connect>=18.3.9,<20"]
