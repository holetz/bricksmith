"""The ``ops backup-code`` command over a fake workspace and a filesystem volume (offline)."""

from __future__ import annotations

import io
import json
import tarfile
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest

from bricksmith.cli.main import main
from bricksmith.io.volumes import FilesystemVolumeClient

if TYPE_CHECKING:
    from pathlib import Path

ROOT = "/Workspace/Shared/proj"
NS = SimpleNamespace


class FakeApi:
    """``workspace.list`` / ``workspace.download`` over a flat dict of paths."""

    def __init__(self) -> None:
        self.files = {
            f"{ROOT}/job.py": (NS(value="FILE"), None, b"print(1)\n"),
            f"{ROOT}/flow": (NS(value="NOTEBOOK"), NS(value="SQL"), b"SELECT 1\n"),
            f"{ROOT}/data.csv": (NS(value="FILE"), None, b"a,b\n"),
        }
        self.downloads: list[str] = []

    def list(self, path: str) -> list[NS]:
        assert path == ROOT
        return [
            NS(path=key, object_type=kind, language=lang, size=len(data), modified_at=0)
            for key, (kind, lang, data) in self.files.items()
        ]

    def download(self, path: str) -> io.BytesIO:
        self.downloads.append(path)
        return io.BytesIO(self.files[path][2])


@pytest.fixture
def fakes(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> tuple[FakeApi, Path]:
    api = FakeApi()
    volumes = tmp_path / "volumes"
    monkeypatch.setattr("bricksmith.ops.cli.default_workspace", lambda _a: NS(workspace=api))
    monkeypatch.setattr("bricksmith.ops.cli.default_volume_client", lambda _a: FilesystemVolumeClient(volumes))
    return api, volumes


BASE = ["--env", "free", "--profile", "p", "ops", "backup-code"]
ARGS = ["--folder", ROOT, "--volume", "main.ops.code", "--date", "2026-12-06"]


def test_preview_by_default_writes_nothing(fakes: tuple[FakeApi, Path], capsys: pytest.CaptureFixture[str]) -> None:
    api, volumes = fakes
    assert main(["--json", *BASE, *ARGS]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["applied"] is False
    assert data["folders"][0]["files"] == ["flow.sql", "job.py"]
    assert data["folders"][0]["skipped"] == [{"path": f"{ROOT}/data.csv", "reason": "extension"}]
    assert api.downloads == []
    assert not volumes.exists()


def test_apply_writes_the_archive(fakes: tuple[FakeApi, Path], capsys: pytest.CaptureFixture[str]) -> None:
    _, volumes = fakes
    assert main([*BASE, *ARGS, "--prefix", "nightly", "--apply"]) == 0
    out = capsys.readouterr().out
    assert "written" in out
    with tarfile.open(volumes / "main/ops/code/nightly/2026-12-06/proj.tgz", "r:gz") as archive:
        assert archive.getnames() == ["proj/flow.sql", "proj/job.py"]


@pytest.mark.usefixtures("fakes")
def test_flags_override_project_settings(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "bricksmith.toml").write_text(
        f'[ops.backup]\nfolders = ["{ROOT}"]\nvolume = "main.ops.code"\nextensions = [".py"]\n', encoding="utf-8"
    )
    project = ["--project", str(tmp_path), "--date", "2026-12-06"]
    assert main(["--json", *BASE, *project]) == 0
    assert json.loads(capsys.readouterr().out)["folders"][0]["files"] == ["job.py"]
    assert main(["--json", *BASE, *project, "--extension", "CSV", "--volume", "c.s.v"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["folders"][0]["files"] == ["data.csv"]
    assert data["volume"] == "c.s.v"


@pytest.mark.usefixtures("fakes")
def test_refusals(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--env", "free", "ops", "backup-code", *ARGS]) == 2  # no profile
    assert "--profile" in capsys.readouterr().err
    assert main([*BASE, "--folder", ROOT, "--date", "2026-12-06"]) != 0  # no volume
    assert "no volume" in capsys.readouterr().err
    assert main([*BASE, "--volume", "main.ops.code"]) != 0  # no folder
    assert "at least one" in capsys.readouterr().err
