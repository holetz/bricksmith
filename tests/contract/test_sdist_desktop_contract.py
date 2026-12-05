"""The sdist ships ``desktop/contract.json``, which a shipped desktop contract test reads (slow; builds it)."""

from __future__ import annotations

import subprocess
import tarfile
from pathlib import Path

import pytest
import verify_dist

ROOT = Path(verify_dist.__file__).resolve().parents[1]
CONTRACT_TEST = "tests/unit/portal/test_portal_desktop_contract.py"


@pytest.mark.slow
def test_sdist_carries_the_desktop_contract_and_not_the_rust_crate(tmp_path: Path) -> None:
    out = tmp_path / "dist"
    build = subprocess.run(
        ["uv", "build", "--sdist", "--quiet", "--out-dir", str(out), str(ROOT)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert build.returncode == 0, build.stdout + build.stderr
    (sdist,) = out.glob("*.tar.gz")
    with tarfile.open(sdist) as archive:
        names = archive.getnames()
        root = names[0].split("/")[0]
        assert f"{root}/desktop/contract.json" in names
        assert f"{root}/{CONTRACT_TEST}" in names
        assert not [n for n in names if "/desktop/src-tauri/" in n]
        assert not [n for n in names if "/desktop/ui/" in n]
        archive.extractall(tmp_path / "x", filter="data")
    unpacked = tmp_path / "x" / root
    contract = unpacked / "desktop" / "contract.json"
    assert contract.read_bytes() == (ROOT / "desktop" / "contract.json").read_bytes()
    assert (unpacked / CONTRACT_TEST).is_file()
