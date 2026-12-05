from __future__ import annotations

import subprocess
import sys
from typing import TYPE_CHECKING

from bricksmith.portal import work
from bricksmith.portal.work import GitStoreSource, QuenchingCliSource, WorkSource, open_work_source

if TYPE_CHECKING:
    from pathlib import Path

    import pytest


def test_launcher_wins(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("QUENCHING_CQ", "/somewhere/cq")
    source = open_work_source(tmp_path)
    assert isinstance(source, QuenchingCliSource)
    assert isinstance(source, WorkSource)


def test_fallback_without_a_launcher(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("QUENCHING_CQ", raising=False)
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    source = open_work_source(tmp_path)
    assert isinstance(source, GitStoreSource)
    assert isinstance(source, WorkSource)


def test_prefer_launcher_false_forces_the_fallback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("QUENCHING_CQ", "/somewhere/cq")
    assert isinstance(open_work_source(tmp_path, prefer_launcher=False), GitStoreSource)


def test_public_exports_resolve() -> None:
    for name in work.__all__:
        assert hasattr(work, name)


def test_root_import_stays_light() -> None:
    out = subprocess.run(
        [sys.executable, "-c", "import sys, bricksmith.portal.work; print('fastapi' in sys.modules)"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert out.stdout.strip() == "False"
