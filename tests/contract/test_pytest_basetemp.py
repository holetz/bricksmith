"""The suite keeps one pytest basetemp per checkout so parallel worktree slots never prune each other's."""

from __future__ import annotations

import tempfile
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING

from tests.conftest import pytest_configure

if TYPE_CHECKING:
    import pytest


def _config(root: Path, basetemp: Path | None = None) -> pytest.Config:
    return SimpleNamespace(rootpath=root, option=SimpleNamespace(basetemp=basetemp))  # type: ignore[return-value]


def test_each_checkout_gets_its_own_basetemp_outside_the_checkout(tmp_path: Path) -> None:
    first, second = tmp_path / "slot-1", tmp_path / "slot-2"
    first.mkdir()
    second.mkdir()
    one, two = _config(first), _config(second)

    pytest_configure(one)
    pytest_configure(two)

    assert one.option.basetemp != two.option.basetemp
    for config, root in ((one, first), (two, second)):
        basetemp = Path(config.option.basetemp)
        assert basetemp.parent == Path(tempfile.gettempdir())
        assert root not in basetemp.parents


def test_the_same_checkout_keeps_the_same_basetemp(tmp_path: Path) -> None:
    one, two = _config(tmp_path), _config(tmp_path)

    pytest_configure(one)
    pytest_configure(two)

    assert one.option.basetemp == two.option.basetemp


def test_an_explicit_basetemp_is_left_alone(tmp_path: Path) -> None:
    explicit = tmp_path / "chosen"
    config = _config(tmp_path, explicit)

    pytest_configure(config)

    assert config.option.basetemp == explicit
