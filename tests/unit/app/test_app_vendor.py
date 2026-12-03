"""The vendored interface libraries: shipped files match the pinned manifest; the wheel carries the page's assets."""
# ruff: noqa: PT018 - dense assertions

from __future__ import annotations

import shutil
import subprocess
import zipfile
from importlib.resources import files
from typing import TYPE_CHECKING

import pytest
import vendor_app_assets as vendor

if TYPE_CHECKING:
    from pathlib import Path

STATIC = files("bricksmith.app") / "static"
REPO = vendor.VENDOR.parents[4]


def test_the_vendored_files_match_the_manifest() -> None:
    manifest = vendor.load()
    assert vendor.check_files(manifest) == []
    names = {entry["file"] for entry in manifest["files"]}
    assert {"htm-preact-standalone.module.js", "echarts.min.js", "htm.LICENSE", "preact.LICENSE",
            "echarts.LICENSE"} <= names  # fmt: skip
    assert all(len(entry["sha256"]) == 64 and entry["version"] for entry in manifest["files"])


def test_a_checkout_never_converts_the_bytes_of_the_shipped_assets() -> None:
    git = shutil.which("git")
    if git is None or not (REPO / ".git").exists():
        pytest.skip("needs a git checkout")
    paths = ["src/bricksmith/app/static/vendor/echarts.min.js", "src/bricksmith/app/static/index.html"]
    command = [git, "check-attr", "text", "eol", "--", *paths]
    found = subprocess.run(command, cwd=REPO, capture_output=True, text=True, check=True).stdout.splitlines()
    assert f"{paths[0]}: text: unset" in found
    assert f"{paths[1]}: eol: lf" in found


def test_a_changed_or_missing_vendored_file_is_reported(tmp_path: Path) -> None:
    manifest = vendor.load()
    for entry in manifest["files"]:
        (tmp_path / entry["file"]).write_bytes(vendor.VENDOR.joinpath(entry["file"]).read_bytes())
    (tmp_path / "echarts.min.js").write_bytes(b"changed")
    (tmp_path / "htm.LICENSE").unlink()
    problems = vendor.check_files(manifest, tmp_path)
    assert len(problems) == 2 and any("echarts.min.js" in p for p in problems) and any("missing" in p for p in problems)


def test_the_refresh_script_checks_without_the_network(capsys: pytest.CaptureFixture[str]) -> None:
    assert vendor.main(["--check"]) == 0
    assert capsys.readouterr().err == ""


def test_the_vendored_libraries_keep_their_licences() -> None:
    assert "Apache License" in STATIC.joinpath("vendor/htm.LICENSE").read_text(encoding="utf-8")
    assert "MIT License" in STATIC.joinpath("vendor/preact.LICENSE").read_text(encoding="utf-8")
    assert "Apache License" in STATIC.joinpath("vendor/echarts.LICENSE").read_text(encoding="utf-8")


@pytest.mark.skipif(shutil.which("uv") is None, reason="uv is not installed")
def test_the_wheel_ships_the_vendored_files_and_the_page_modules(tmp_path: Path) -> None:
    root = vendor.VENDOR.parents[4]
    done = subprocess.run(
        ["uv", "build", "--wheel", "--out-dir", str(tmp_path), str(root)], capture_output=True, text=True, check=False
    )
    assert done.returncode == 0, done.stderr
    with zipfile.ZipFile(next(tmp_path.glob("*.whl"))) as wheel:
        names = set(wheel.namelist())
    base = "bricksmith/app/static/"
    assert base + "vendor/echarts.min.js" in names and base + "vendor/htm-preact-standalone.module.js" in names
    assert base + "vendor/manifest.json" in names and base + "index.html" in names and base + "app.css" in names
    assert base + "js/main.js" in names and base + "js/series.js" in names
