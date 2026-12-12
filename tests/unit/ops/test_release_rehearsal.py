"""The release rehearsal: step order, skips, the version edit and a working tree left untouched."""
# ruff: noqa: PT018 - dense assertions

from __future__ import annotations

import json
import shutil
import subprocess
from typing import TYPE_CHECKING

import pytest
import release

if TYPE_CHECKING:
    from pathlib import Path

PYPROJECT = """[project]
name = "demo"
version = "0.0.0"
classifiers = [
  "Typing :: Typed",
  "Private :: Do Not Upload",
]
"""


def _git(path: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args], cwd=path, check=True, capture_output=True
    )


def _repo(tmp_path: Path, pin: str = "0.0.0") -> Path:
    root = tmp_path / "repo"
    (root / "template" / "project").mkdir(parents=True)
    (root / "pyproject.toml").write_text(PYPROJECT, encoding="utf-8")
    (root / "template" / "project" / "pyproject.toml.jinja").write_text(
        f'dependencies = ["bricksmith[bundle]=={pin}"]\n', encoding="utf-8"
    )
    _git(root, "init", "-q")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "init")
    return root


class Fake:
    """A recording runner; ``fail`` names a command word that exits 1."""

    def __init__(self, fail: str | None = None) -> None:
        self.calls: list[list[str]] = []
        self.fail = fail

    def __call__(self, command: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
        self.calls.append(command)
        if command[0] == "git":
            return subprocess.run(command, cwd=cwd, capture_output=True, text=True, check=False)
        if self.fail and self.fail in " ".join(command):
            return subprocess.CompletedProcess(command, 1, "", "boom\n")
        out = "released 0.1.0: 3 fragment(s) moved into CHANGELOG.md\n" if "changelog.py" in " ".join(command) else ""
        return subprocess.CompletedProcess(command, 0, out, "")


def _tools(runner: Fake, *, java: bool = True, denylist: Path | None = None) -> release.Tools:
    return release.Tools(
        runner,
        which=lambda name: f"/usr/bin/{name}" if java else None,
        denylist=denylist,
        history=lambda _root: (release.PASSED, "scanned"),
    )


def _states(report: release.Report) -> dict[str, str]:
    return {s.name: s.state for s in report.steps}


def test_steps_run_in_the_declared_order_and_the_tree_is_untouched(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    before = subprocess.run(
        ["git", "status", "--porcelain"], cwd=root, capture_output=True, text=True, check=True
    ).stdout
    runner = Fake()
    report, kept = release.rehearse(root, "0.0.1", _tools(runner), keep=False)
    after = subprocess.run(
        ["git", "status", "--porcelain"], cwd=root, capture_output=True, text=True, check=True
    ).stdout
    assert before == after == ""
    assert kept is None
    assert [s.name for s in report.steps] == [
        "version",
        "template pin",
        "changelog",
        "kernel",
        "build",
        "clean install",
        "kernel packaging",
        "leak scan, tree",
        "leak scan, history",
    ]
    commands = [c for c in runner.calls if c[0] != "git"]
    assert [c[1] if c[0] == "python3" else c[0] for c in commands] == [
        "scripts/changelog.py",
        "scripts/build_kernel.py",
        "uv",
        "scripts/verify_dist.py",
        "scripts/leak_check.py",
    ]
    assert "--require-kernel" in commands[3]
    assert _states(report)["template pin"] == release.FAILED  # the template still pins 0.0.0
    assert report.exit_code == release.EXIT_FAILED


def test_a_failed_step_skips_its_dependents(tmp_path: Path) -> None:
    report, _ = release.rehearse(_repo(tmp_path), "0.0.1", _tools(Fake(fail="changelog.py")))
    states = _states(report)
    assert states["changelog"] == release.FAILED
    assert states["build"] == release.SKIPPED and "changelog failed" in report.steps[4].detail
    assert states["clean install"] == release.SKIPPED
    assert states["leak scan, tree"] == release.PASSED
    assert report.steps[2].output_tail == ["boom"]


def test_changelog_step_reports_the_consumed_fragments(tmp_path: Path) -> None:
    report, _ = release.rehearse(_repo(tmp_path, pin="0.0.1"), "0.0.1", _tools(Fake()))
    changelog = next(s for s in report.steps if s.name == "changelog")
    assert changelog.detail == "3 fragment(s) consumed"
    assert _states(report)["template pin"] == release.PASSED
    assert report.exit_code == 0


def test_a_missing_jdk_skips_the_kernel_and_its_packaging_check(tmp_path: Path) -> None:
    runner = Fake()
    report, _ = release.rehearse(_repo(tmp_path, pin="0.0.1"), "0.0.1", _tools(runner, java=False))
    states = _states(report)
    assert states["kernel"] == release.SKIPPED
    assert report.steps[3].detail == "no JDK"
    assert states["kernel packaging"] == release.SKIPPED
    assert states["build"] == release.PASSED
    verify = next(c for c in runner.calls if "verify_dist.py" in " ".join(c))
    assert "--require-kernel" not in verify
    assert report.exit_code == 0


def test_the_history_scan_is_skipped_without_a_denylist(tmp_path: Path) -> None:
    runner = Fake()
    report, _ = release.rehearse(_repo(tmp_path), "0.0.1", _tools(runner))
    history = report.steps[-1]
    assert (history.state, history.detail) == (release.SKIPPED, "no denylist")
    assert "--generic-only" in next(c for c in runner.calls if "leak_check.py" in " ".join(c))


def test_the_denylist_selects_the_full_leak_scan(tmp_path: Path) -> None:
    denylist = tmp_path / "denylist.txt"
    denylist.write_text("nothing-matches\n", encoding="utf-8")
    runner = Fake()
    report, _ = release.rehearse(_repo(tmp_path), "0.0.1", _tools(runner, denylist=denylist))
    leak = next(c for c in runner.calls if "leak_check.py" in " ".join(c))
    assert leak == ["python3", "scripts/leak_check.py", "--all"]
    assert report.steps[-1].state == release.PASSED
    assert report.denylist == "private denylist"


def test_apply_version_sets_the_version_and_drops_the_classifier() -> None:
    edited = release.apply_version(PYPROJECT, "0.1.0")
    assert 'version = "0.1.0"' in edited
    assert "Private :: Do Not Upload" not in edited
    assert '"Typing :: Typed",' in edited


@pytest.mark.parametrize("version", ["0.0.0", "0.1", "v0.1.0", "0.1.0rc1", "1.0.0.1"])
def test_apply_version_refuses_a_version_that_is_not_greater_or_not_semver(version: str) -> None:
    with pytest.raises(ValueError, match="version"):
        release.apply_version(PYPROJECT, version)


def test_cli_refuses_a_bad_version_and_prints_json(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = _repo(tmp_path, pin="0.0.1")
    assert release.main(["rehearse", "0.0.0"], root=root, tools=_tools(Fake())) == 2
    assert "not greater" in capsys.readouterr().err
    assert release.main(["rehearse", "0.0.1", "--json"], root=root, tools=_tools(Fake())) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["version"] == "0.0.1" and payload["exit_code"] == 0
    assert [s["state"] for s in payload["steps"]].count("failed") == 0


def test_keep_leaves_the_copy(tmp_path: Path) -> None:
    _, kept = release.rehearse(_repo(tmp_path), "0.0.1", _tools(Fake()), keep=True)
    assert kept is not None and (kept / "pyproject.toml").read_text(encoding="utf-8").count('version = "0.0.1"') == 1
    shutil.rmtree(kept)
