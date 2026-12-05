"""The desktop release helper: tag guard, checksums, portable zip and the optional updater manifest."""
# ruff: noqa: PT018 - dense assertions

from __future__ import annotations

import hashlib
import json
import zipfile
from typing import TYPE_CHECKING

import desktop_release as release
import pytest

if TYPE_CHECKING:
    from pathlib import Path


def _config(tmp_path: Path, version: str = "1.2.3") -> Path:
    path = tmp_path / "tauri.conf.json"
    path.write_text(json.dumps({"version": version}), encoding="utf-8")
    return path


def test_check_version_accepts_the_matching_tag(tmp_path: Path) -> None:
    assert release.check_version("desktop-v1.2.3", _config(tmp_path)) == "1.2.3"


@pytest.mark.parametrize("tag", ["v1.2.3", "desktop-v1.2.4", "desktop-v"])
def test_check_version_refuses_a_wrong_tag(tmp_path: Path, tag: str) -> None:
    with pytest.raises(ValueError, match="tag"):
        release.check_version(tag, _config(tmp_path))


def test_repository_config_has_a_version() -> None:
    assert release.config_version()


def test_checksums_list_every_file_sorted_and_skip_themselves(tmp_path: Path) -> None:
    (tmp_path / "b.deb").write_bytes(b"bee")
    (tmp_path / "a.zip").write_bytes(b"ay")
    release.write_checksums(tmp_path)
    again = release.write_checksums(tmp_path)
    lines = again.read_text(encoding="utf-8").splitlines()
    assert lines == [f"{hashlib.sha256(b'ay').hexdigest()}  a.zip", f"{hashlib.sha256(b'bee').hexdigest()}  b.deb"]


def test_portable_zip_is_flat(tmp_path: Path) -> None:
    exe = tmp_path / "app.exe"
    notice = tmp_path / "NOTICE"
    exe.write_bytes(b"x")
    notice.write_text("n", encoding="utf-8")
    out = release.portable_zip(exe, tmp_path / "out" / "app.zip", [notice])
    with zipfile.ZipFile(out) as archive:
        assert sorted(archive.namelist()) == ["NOTICE", "app.exe"]


def test_manifest_uses_signed_bundles_only(tmp_path: Path) -> None:
    (tmp_path / "bricksmith_1.2.3_amd64.AppImage").write_bytes(b"a")
    (tmp_path / "bricksmith_1.2.3_amd64.AppImage.sig").write_text("SIG-LINUX\n", encoding="utf-8")
    (tmp_path / "bricksmith_1.2.3_x64-setup.exe").write_bytes(b"w")
    manifest = release.build_manifest(tmp_path, "desktop-v1.2.3", "owner/repo")
    assert manifest["version"] == "1.2.3"
    platforms = manifest["platforms"]
    assert isinstance(platforms, dict) and set(platforms) == {"linux-x86_64"}
    assert platforms["linux-x86_64"] == {
        "signature": "SIG-LINUX",
        "url": "https://github.com/owner/repo/releases/download/desktop-v1.2.3/bricksmith_1.2.3_amd64.AppImage",
    }


def test_manifest_without_signatures_is_refused(tmp_path: Path) -> None:
    (tmp_path / "bricksmith_1.2.3_amd64.AppImage").write_bytes(b"a")
    with pytest.raises(ValueError, match="signed bundle"):
        release.build_manifest(tmp_path, "desktop-v1.2.3", "owner/repo")


def test_main_reports_a_refusal_with_exit_one(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert release.main(["manifest", str(tmp_path), "--tag", "desktop-v1.2.3", "--repo", "o/r"]) == 1
    assert "desktop_release:" in capsys.readouterr().err


def test_main_writes_checksums(tmp_path: Path) -> None:
    (tmp_path / "f").write_bytes(b"1")
    assert release.main(["checksums", str(tmp_path)]) == 0
    assert (tmp_path / "SHA256SUMS").is_file()
