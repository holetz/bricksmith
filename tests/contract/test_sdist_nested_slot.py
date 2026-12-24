"""The sdist ignores worktree slots nested in the checkout, and a slot's own build keeps ``.env`` out (slow; builds it).

Both builds run over a real clone with a real nested worktree: hatch reads the root ``.gitignore`` and drops all of its
rules when the project's own path matches one of them, which a copied directory elsewhere would not show.
"""

from __future__ import annotations

import shutil
import subprocess
import tarfile
from pathlib import Path

import pytest
import verify_dist

ROOT = Path(verify_dist.__file__).resolve().parents[1]
SLOT = ".worktrees/bricksmith-slot-1"


def _run(*command: str) -> None:
    result = subprocess.run(command, capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stdout + result.stderr


def _sdist_members(project: Path, out: Path) -> list[str]:
    """Build the sdist of ``project`` and return its members relative to the archive's root directory."""
    _run("uv", "build", "--sdist", "--quiet", "--out-dir", str(out), str(project))
    (sdist,) = out.glob("*.tar.gz")
    with tarfile.open(sdist) as archive:
        return [name.partition("/")[2] for name in archive.getnames()]


@pytest.fixture(scope="module")
def checkout(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Return a clone with one nested slot, both carrying this tree's packaging rules, committed or not."""
    clone = tmp_path_factory.mktemp("nested-slot") / "checkout"
    _run("git", "clone", "--quiet", str(ROOT), str(clone))
    with (clone / ".git" / "info" / "exclude").open("a", encoding="utf-8") as exclude:
        exclude.write("/.worktrees/\n")
    slot = clone / SLOT
    _run("git", "-C", str(clone), "worktree", "add", "--quiet", "--detach", str(slot))
    for tree in (clone, slot):
        for name in (".gitignore", "pyproject.toml"):
            shutil.copyfile(ROOT / name, tree / name)
    (slot / ".env").write_text("DUMMY=1\n", encoding="utf-8")
    return clone


@pytest.mark.slow
def test_a_build_from_the_checkout_packs_nothing_of_a_nested_slot(checkout: Path, tmp_path: Path) -> None:
    assert (checkout / SLOT / ".env.example").is_file()
    members = _sdist_members(checkout, tmp_path / "dist")
    assert ".env.example" in members
    assert [name for name in members if name.startswith(".worktrees/")] == []


@pytest.mark.slow
def test_a_build_from_inside_a_slot_leaves_its_env_file_out(checkout: Path, tmp_path: Path) -> None:
    slot = checkout / SLOT
    assert (slot / ".env").is_file()
    members = _sdist_members(slot, tmp_path / "dist")
    assert ".env.example" in members
    assert [name for name in members if Path(name).name == ".env"] == []
