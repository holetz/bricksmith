"""Deterministic model volume layout, created only for development environments."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from bricksmith.io import ArtifactStore, FilesystemVolumeClient, PathError
from bricksmith.mlops.errors import ModelError
from bricksmith.mlops.volume_paths import ModelVolumePaths

if TYPE_CHECKING:
    from pathlib import Path


def test_paths_are_deterministic() -> None:
    first, second = ModelVolumePaths("scorecard"), ModelVolumePaths("scorecard")
    assert (
        first.all()
        == second.all()
        == (
            "models/scorecard/tables",
            "models/scorecard/tracking",
            "models/scorecard/artifacts",
        )
    )
    assert ModelVolumePaths("m", prefix="ml/work").artifacts == "ml/work/m/artifacts"


@pytest.mark.parametrize("bad", ["", "a/b", "../x", "1abc", "with space"])
def test_unsafe_model_names_are_refused(bad: str) -> None:
    with pytest.raises(ModelError):
        ModelVolumePaths(bad)


def test_unsafe_prefix_is_refused() -> None:
    with pytest.raises(PathError):
        ModelVolumePaths("m", prefix="../up")


def test_ensure_creates_only_in_dev_environments(tmp_path: Path) -> None:
    store = ArtifactStore("main.sandbox.ml", FilesystemVolumeClient(tmp_path))
    paths = ModelVolumePaths("scorecard")
    with pytest.raises(ModelError, match="prod"):
        paths.ensure(store, "prod")
    assert list(tmp_path.iterdir()) == []
    made = paths.ensure(store, "free")
    assert set(made) == {"tables", "tracking", "artifacts"}
    assert (tmp_path / "main/sandbox/ml/models/scorecard/tracking").is_dir()
    assert paths.ensure(store, "free") == made
    custom = ModelVolumePaths("other").ensure(store, "staging", dev_environments=("staging",))
    assert custom["tables"].endswith("models/other/tables")
