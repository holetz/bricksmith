"""Workspace code backup over a fake workspace listing and a filesystem volume (offline)."""

from __future__ import annotations

import io
import tarfile
import textwrap
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest

from bricksmith.io.volumes import FilesystemVolumeClient
from bricksmith.ops.backup import (
    DEFAULT_EXTENSIONS,
    BackupConfig,
    SdkWorkspaceSource,
    WorkspaceObject,
    archive_name,
    build_config,
    load_backup_settings,
    plan_backup,
    run_backup,
)
from bricksmith.ops.errors import OpsConfigError

if TYPE_CHECKING:
    from pathlib import Path

ROOT = "/Workspace/Users/someone@example.com/proj"
VOLUME = "main.ops.backups"


class FakeWorkspace:
    """A tree of workspace objects with content; records every export."""

    def __init__(self, objects: dict[str, tuple[WorkspaceObject, bytes]]) -> None:
        self.objects = objects
        self.exported: list[str] = []

    def list(self, path: str) -> list[WorkspaceObject]:
        base = path.rstrip("/")
        if base not in self.objects and not any(key.startswith(base + "/") for key in self.objects):
            msg = f"{path} does not exist"
            raise FileNotFoundError(msg)
        return [obj for key, (obj, _) in self.objects.items() if key.rsplit("/", 1)[0] == base and key != base]

    def export(self, obj: WorkspaceObject, max_bytes: int) -> bytes:
        self.exported.append(obj.path)
        return self.objects[obj.path][1][: max_bytes + 1]


def entry(rel: str, kind: str, data: bytes = b"", *, language: str | None = None, size: int | None = None) -> tuple:
    path = f"{ROOT}/{rel}"
    return path, (
        WorkspaceObject(path, kind, language, len(data) if size is None and kind == "FILE" else size, 2_000),
        data,
    )


def tree() -> FakeWorkspace:
    rows = [
        entry("main.py", "FILE", b"print('hi')\n"),
        entry("README.MD", "FILE", b"# readme\n"),
        entry("logo.png", "FILE", b"\x89PNG"),
        entry(".env", "FILE", b"SECRET=1"),
        entry("etl", "DIRECTORY"),
        entry("etl/load", "NOTEBOOK", b"# Databricks notebook source\nx = 1\n", language="PYTHON"),
        entry("etl/query", "NOTEBOOK", b"-- Databricks notebook source\nSELECT 1\n", language="SQL"),
        entry("etl/big.json", "FILE", b"{}", size=10_000_000),
        entry("etl/lib", "LIBRARY"),
        entry(".git", "DIRECTORY"),
        entry(".git/config.txt", "FILE", b"x"),
        entry(".hidden", "DIRECTORY"),
        entry(".hidden/tool.py", "FILE", b"x"),
        entry("linked", "REPO"),
        entry("linked/code.py", "FILE", b"print(2)\n"),
    ]
    return FakeWorkspace(dict(rows))


def config(**kwargs: object) -> BackupConfig:
    return BackupConfig(folders=(ROOT,), volume=VOLUME, **kwargs)  # type: ignore[arg-type]


def test_plan_selects_code_and_skips_with_reasons() -> None:
    source = tree()
    report = plan_backup(source, config(), date="2026-12-06")
    folder = report.folders[0]
    assert [item.member for item in folder.selected] == ["README.MD", "etl/load.py", "etl/query.sql", "main.py"]
    reasons = {item.path.removeprefix(ROOT + "/"): item.reason for item in folder.skipped}
    assert reasons == {
        ".env": "hidden",
        ".git": "hidden",
        ".hidden": "hidden",
        "etl/big.json": "too-large",
        "etl/lib": "unsupported",
        "linked": "git-folder",
        "logo.png": "extension",
    }
    assert folder.archive == "2026-12-06/proj.tgz"
    assert folder.state == "planned"
    assert source.exported == []  # a plan reads no content
    assert not report.applied


def test_run_writes_one_dated_archive_per_folder(tmp_path: Path) -> None:
    client = FilesystemVolumeClient(tmp_path)
    report = run_backup(tree(), client, config(prefix="code", include_git_folders=True), date="2026-12-06")
    folder = report.folders[0]
    target = tmp_path / "main/ops/backups/code/2026-12-06/proj.tgz"
    assert folder.written == "/Volumes/main/ops/backups/code/2026-12-06/proj.tgz"
    assert target.stat().st_size == folder.size
    with tarfile.open(target, "r:gz") as archive:
        names = archive.getnames()
        assert names == sorted(names)
        assert names == [
            "proj/README.MD",
            "proj/etl/load.py",
            "proj/etl/query.sql",
            "proj/linked/code.py",
            "proj/main.py",
        ]
        member = archive.extractfile("proj/etl/load.py")
        assert member is not None
        assert member.read().endswith(b"x = 1\n")
        assert archive.getmember("proj/main.py").mtime == 2
    assert report.applied
    assert folder.state == "written"
    assert folder.sha256


def test_export_over_the_cap_is_skipped_and_empty_folder_writes_nothing(tmp_path: Path) -> None:
    rows = [entry("a.py", "NOTEBOOK", b"x" * 50, language="PYTHON"), entry("b.py", "FILE", b"ok")]
    source = FakeWorkspace(dict(rows))
    report = run_backup(source, FilesystemVolumeClient(tmp_path), config(max_file_bytes=10), date="2026-12-06")
    folder = report.folders[0]
    assert [item.member for item in folder.selected] == ["b.py"]
    assert [(s.path.rsplit("/", 1)[-1], s.reason) for s in folder.skipped] == [("a.py", "too-large")]

    only_binary = FakeWorkspace(dict([entry("x.bin", "FILE", b"\0")]))
    empty = run_backup(only_binary, FilesystemVolumeClient(tmp_path / "e"), config(), date="2026-12-06")
    assert empty.folders[0].state == "empty"
    assert not (tmp_path / "e").exists()


def test_missing_folder_fails_before_any_write(tmp_path: Path) -> None:
    other = "/Workspace/Shared/missing"
    cfg = BackupConfig(folders=(ROOT, other), volume=VOLUME)
    with pytest.raises(OpsConfigError, match="cannot be listed"):
        run_backup(tree(), FilesystemVolumeClient(tmp_path), cfg, date="2026-12-06")
    assert list(tmp_path.iterdir()) == []


def test_config_validation() -> None:
    with pytest.raises(OpsConfigError, match="same archive name"):
        BackupConfig(folders=("/a/proj", "/b/proj"), volume=VOLUME)
    with pytest.raises(OpsConfigError, match="at least one"):
        BackupConfig(folders=(), volume=VOLUME)
    with pytest.raises(OpsConfigError, match="absolute"):
        BackupConfig(folders=("rel",), volume=VOLUME)
    with pytest.raises(OpsConfigError, match=r"catalog\.schema\.volume"):
        BackupConfig(folders=(ROOT,), volume="nope")
    with pytest.raises(OpsConfigError, match="segment"):
        BackupConfig(folders=(ROOT,), volume=VOLUME, prefix="../up")
    with pytest.raises(OpsConfigError, match="positive"):
        BackupConfig(folders=(ROOT,), volume=VOLUME, max_file_bytes=0)
    with pytest.raises(OpsConfigError, match=r"'\.py'"):
        BackupConfig(folders=(ROOT,), volume=VOLUME, extensions=frozenset({"py"}))
    with pytest.raises(OpsConfigError, match="YYYY-MM-DD"):
        plan_backup(tree(), config(), date="today")
    assert archive_name("/Workspace/Users/a b/My Proj!/") == "My_Proj_"


def test_settings_from_file_and_overrides(tmp_path: Path) -> None:
    assert load_backup_settings(tmp_path) == {}
    (tmp_path / "bricksmith.toml").write_text(
        textwrap.dedent(
            f"""
            [ops.backup]
            folders = ["{ROOT}"]
            volume = "{VOLUME}"
            extensions = ["PY", ".sql"]
            max_file_bytes = 100
            include_git_folders = true
            """
        ),
        encoding="utf-8",
    )
    settings = load_backup_settings(tmp_path)
    cfg = build_config(settings, {"prefix": "nightly", "folders": (), "volume": None})
    assert cfg.folders == (ROOT,)
    assert cfg.volume == VOLUME
    assert cfg.prefix == "nightly"
    assert cfg.extensions == frozenset({".py", ".sql"})
    assert cfg.max_file_bytes == 100
    assert cfg.include_git_folders
    flags = build_config(settings, {"folders": ("/Workspace/Shared/x",), "volume": "c.s.v"})
    assert flags.folders == ("/Workspace/Shared/x",)
    assert flags.volume == "c.s.v"
    assert build_config({}, {"folders": (ROOT,), "volume": VOLUME}).extensions == DEFAULT_EXTENSIONS
    with pytest.raises(OpsConfigError, match="no volume"):
        build_config({}, {"folders": (ROOT,)})


@pytest.mark.parametrize(
    ("body", "match"),
    [
        ("[ops.backup]\nunknown = 1\n", "unknown"),
        ("[ops.backup]\nfolders = 'x'\n", "list of strings"),
        ("[ops.backup]\nvolume = 1\n", "string"),
        ("[ops.backup]\nmax_file_bytes = true\n", "positive"),
        ("[ops.backup]\ninclude_git_folders = 'yes'\n", "true or false"),
        ("[ops]\nbackup = 1\n", "must be a table"),
        ("[ops.backup\n", "not valid TOML"),
    ],
)
def test_invalid_settings(tmp_path: Path, body: str, match: str) -> None:
    (tmp_path / "bricksmith.toml").write_text(body, encoding="utf-8")
    with pytest.raises(OpsConfigError, match=match):
        load_backup_settings(tmp_path)


def test_sdk_source_adapts_listing_and_download() -> None:
    enum = SimpleNamespace
    items = [
        SimpleNamespace(
            path=f"{ROOT}/n", object_type=enum(value="NOTEBOOK"), language=enum(value="SCALA"), size=None, modified_at=5
        ),
        SimpleNamespace(
            path=f"{ROOT}/d", object_type=enum(value="DIRECTORY"), language=None, size=None, modified_at=None
        ),
    ]
    calls: list[tuple[str, str]] = []

    class Api:
        def list(self, path: str) -> list[SimpleNamespace]:
            calls.append(("list", path))
            return items

        def download(self, path: str) -> io.BytesIO:
            calls.append(("download", path))
            return io.BytesIO(b"0123456789")

    source = SdkWorkspaceSource(SimpleNamespace(workspace=Api()))
    listed = source.list(ROOT)
    assert listed[0] == WorkspaceObject(f"{ROOT}/n", "NOTEBOOK", "SCALA", None, 5)
    assert listed[1].object_type == "DIRECTORY"
    assert listed[1].language is None
    assert source.export(listed[0], 3) == b"0123"
    assert calls == [("list", ROOT), ("download", f"{ROOT}/n")]


def test_report_text_and_dict(tmp_path: Path) -> None:
    preview = plan_backup(tree(), config(), date="2026-12-06")
    text = preview.to_text()
    assert "preview (pass --apply to write)" in text
    assert "4 file(s), planned" in text
    assert "skipped: 1 extension, 1 git-folder, 3 hidden, 1 too-large, 1 unsupported" in text
    data = run_backup(tree(), FilesystemVolumeClient(tmp_path), config(), date="2026-12-06").to_dict()
    assert data["applied"] is True
    assert data["volume"] == VOLUME
    folder = data["folders"][0]  # type: ignore[index]
    assert folder["state"] == "written"
    assert folder["files"][0] == "README.MD"
