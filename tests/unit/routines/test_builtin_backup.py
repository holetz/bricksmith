"""The ``code-backup`` routine over a fake workspace and a filesystem volume; no workspace."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest

from bricksmith.context import ExecutionContext
from bricksmith.errors import ValidationError
from bricksmith.io.volumes import FilesystemVolumeClient
from bricksmith.ops import backup_routine
from bricksmith.ops.backup import WorkspaceObject
from bricksmith.ops.backup_routine import code_backup
from bricksmith.routines.model import RoutineContext, RoutineResult
from bricksmith.routines.registry import BUILTINS, load_routine

if TYPE_CHECKING:
    from pathlib import Path

NOW = datetime(2026, 12, 10, tzinfo=UTC)
ROOT = "/Workspace/proj"
TOML = f'[ops.backup]\nfolders = ["{ROOT}"]\nvolume = "main.ops.backups"\n'


class Workspace:
    def __init__(self, objects: dict[str, WorkspaceObject]) -> None:
        self.objects = objects

    def list(self, path: str) -> list[WorkspaceObject]:
        return [o for key, o in self.objects.items() if key.rsplit("/", 1)[0] == path.rstrip("/")]

    def export(self, _obj: WorkspaceObject, max_bytes: int) -> bytes:
        return b"print(1)\n"[: max_bytes + 1]


def file(name: str, size: int = 9) -> tuple[str, WorkspaceObject]:
    path = f"{ROOT}/{name}"
    return path, WorkspaceObject(path, "FILE", None, size, 1_000)


def run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, objects: dict[str, WorkspaceObject], **options: object
) -> RoutineResult:
    (tmp_path / "bricksmith.toml").write_text(TOML, encoding="utf-8")
    volume = FilesystemVolumeClient(tmp_path / "volumes")
    monkeypatch.setattr(backup_routine, "_clients", lambda _context: (Workspace(objects), volume))
    return code_backup(RoutineContext(tmp_path, ExecutionContext("test"), options, lambda: NOW))


def test_the_routine_is_registered_and_loadable() -> None:
    assert BUILTINS["code-backup"] == "bricksmith.ops.backup_routine:code_backup"
    assert load_routine(BUILTINS["code-backup"]) is code_backup


def test_a_preview_with_code_is_ok_and_writes_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    result = run(tmp_path, monkeypatch, dict([file("main.py")]))
    assert (result.state, result.findings) == ("ok", ())
    assert "planned" in result.summary
    assert not (tmp_path / "volumes").exists()


def test_skipped_files_are_info_and_an_empty_folder_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    skipped = run(tmp_path, monkeypatch, dict([file("main.py"), file("logo.png")]))
    assert skipped.state == "attention"
    assert [(f.code, f.severity) for f in skipped.findings] == [("backup_skipped", "info")]
    empty = run(tmp_path, monkeypatch, dict([file("logo.png")]))
    assert empty.state == "failed"
    assert [f.code for f in empty.findings] == ["backup_empty", "backup_skipped"]


def test_apply_writes_the_archive_to_the_volume(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    result = run(tmp_path, monkeypatch, dict([file("main.py")]), apply=True)
    assert result.state == "ok"
    assert "written" in result.summary
    assert list((tmp_path / "volumes").rglob("*.tgz"))


def test_an_undeclared_backup_and_missing_context_are_unknown(tmp_path: Path) -> None:
    assert code_backup(RoutineContext(tmp_path, ExecutionContext("test"))).state == "unknown"
    (tmp_path / "bricksmith.toml").write_text(TOML, encoding="utf-8")
    assert code_backup(RoutineContext(tmp_path)).state == "unknown"


def test_bad_options_are_refused_and_the_clients_need_a_context(tmp_path: Path) -> None:
    with pytest.raises(ValidationError, match="apply"):
        code_backup(RoutineContext(tmp_path, options={"apply": "yes"}))
    with pytest.raises(ValidationError, match="execution context"):
        backup_routine._clients(RoutineContext(tmp_path))  # noqa: SLF001
