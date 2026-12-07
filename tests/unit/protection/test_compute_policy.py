"""The compute policy per target and origin: declaration, check and enforcement (synthetic principals, no workspace)."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from bricksmith.errors import ConfigError
from bricksmith.tasks.project import load_project

if TYPE_CHECKING:
    from pathlib import Path


def write(root: Path, toml: str) -> None:
    (root / "bricksmith.toml").write_text(toml, encoding="utf-8")


def test_a_target_declares_allowed_compute_and_per_origin_lists(tmp_path: Path) -> None:
    write(
        tmp_path,
        '[targets.prod]\ncompute = ["serverless", "serverless"]\n'
        '[targets.prod.origin_compute]\n"svc" = ["serverless", "job-cluster:*"]\n',
    )
    declared = load_project(tmp_path).targets["prod"]
    assert declared.compute == ("serverless",)
    assert dict(declared.origin_compute) == {"svc": ("serverless", "job-cluster:*")}


def test_a_target_without_policy_declares_none(tmp_path: Path) -> None:
    write(tmp_path, "[targets.dev]\n")
    declared = load_project(tmp_path).targets["dev"]
    assert declared.compute == ()
    assert not declared.origin_compute


@pytest.mark.parametrize(
    "body",
    ["compute = []", 'compute = "serverless"', "compute = [1]", 'origin_compute = ["a"]', "origin_compute = {a = []}"],
)
def test_a_malformed_policy_is_refused(tmp_path: Path, body: str) -> None:
    write(tmp_path, f"[targets.x]\n{body}\n")
    with pytest.raises(ConfigError, match=r"compute"):
        load_project(tmp_path)
