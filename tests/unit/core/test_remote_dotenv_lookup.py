"""The remote harness finds the primary checkout's ``.env`` from a linked worktree, in place and uncopied."""

from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING

import pytest

from tests.fixtures.remote import dotenv_path, primary_checkout

if TYPE_CHECKING:
    from pathlib import Path


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
    )


@pytest.fixture
def primary_and_slot(tmp_path: Path) -> tuple[Path, Path]:
    primary = tmp_path / "primary"
    primary.mkdir()
    _git(primary, "init", "-q")
    (primary / "f.txt").write_text("x", encoding="utf-8")
    _git(primary, "add", "f.txt")
    _git(primary, "commit", "-q", "-m", "init")
    slot = tmp_path / "slot"
    _git(primary, "worktree", "add", "-q", "-b", "work", str(slot))
    return primary.resolve(), slot.resolve()


def test_slot_reads_the_primary_env_in_place(primary_and_slot: tuple[Path, Path]) -> None:
    primary, slot = primary_and_slot
    (primary / ".env").write_text("BRICKSMITH_TEST_ENV=free\n", encoding="utf-8")
    assert primary_checkout(slot) == primary
    assert dotenv_path(slot) == primary / ".env"
    assert not (slot / ".env").exists()


def test_own_env_wins(primary_and_slot: tuple[Path, Path]) -> None:
    primary, slot = primary_and_slot
    (primary / ".env").write_text("A=1\n", encoding="utf-8")
    (slot / ".env").write_text("A=2\n", encoding="utf-8")
    assert dotenv_path(slot) == slot / ".env"


def test_no_env_anywhere(primary_and_slot: tuple[Path, Path]) -> None:
    _, slot = primary_and_slot
    assert dotenv_path(slot) is None


def test_primary_checkout_itself_and_non_git(tmp_path: Path, primary_and_slot: tuple[Path, Path]) -> None:
    primary, _ = primary_and_slot
    assert primary_checkout(primary) == primary
    plain = tmp_path / "plain"
    plain.mkdir()
    assert primary_checkout(plain) == plain
