"""The Genie promotion settings of a protected target: a pass-rate threshold and the declared recreations."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from bricksmith.errors import ConfigError
from bricksmith.tasks.project import load_project

if TYPE_CHECKING:
    from pathlib import Path

PROTECTED = '[targets.prod]\nprotected = true\norigins = ["svc"]\n'


def write(tmp_path: Path, text: str) -> Path:
    (tmp_path / "bricksmith.toml").write_text(text, encoding="utf-8")
    return tmp_path


def test_both_settings_are_parsed(tmp_path: Path) -> None:
    root = write(tmp_path, PROTECTED + 'genie_min_pass_rate = 0.9\ngenie_recreate = ["sales", "sales"]\n')
    declared = load_project(root).targets["prod"]
    assert declared.genie_min_pass_rate == pytest.approx(0.9)
    assert declared.genie_recreate == ("sales",)


def test_the_defaults_declare_nothing(tmp_path: Path) -> None:
    declared = load_project(write(tmp_path, PROTECTED)).targets["prod"]
    assert declared.genie_min_pass_rate is None
    assert declared.genie_recreate == ()


def test_an_integer_threshold_is_a_rate(tmp_path: Path) -> None:
    declared = load_project(write(tmp_path, PROTECTED + "genie_min_pass_rate = 1\n")).targets["prod"]
    assert declared.genie_min_pass_rate == pytest.approx(1.0)


@pytest.mark.parametrize(
    ("line", "message"),
    [
        ("genie_min_pass_rate = 1.5", "genie_min_pass_rate must be a number from 0 to 1"),
        ("genie_min_pass_rate = -0.1", "genie_min_pass_rate must be a number from 0 to 1"),
        ('genie_min_pass_rate = "high"', "genie_min_pass_rate must be a number from 0 to 1"),
        ("genie_min_pass_rate = true", "genie_min_pass_rate must be a number from 0 to 1"),
        ('genie_recreate = "sales"', "genie_recreate must be a list of Genie space keys"),
        ('genie_recreate = ["genie_spaces.sales"]', "genie_recreate must be a list of Genie space keys"),
    ],
)
def test_a_malformed_value_is_refused(tmp_path: Path, line: str, message: str) -> None:
    with pytest.raises(ConfigError, match=message):
        load_project(write(tmp_path, PROTECTED + line + "\n"))


def test_an_unprotected_target_declares_neither(tmp_path: Path) -> None:
    text = '[targets.dev]\ngenie_min_pass_rate = 0.5\ngenie_recreate = ["sales"]\n'
    with pytest.raises(ConfigError, match="genie_min_pass_rate and genie_recreate apply only to a protected target"):
        load_project(write(tmp_path, text))
