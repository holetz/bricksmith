"""The changelog fragment script validates, orders and renders fragments, and parallel branches merge cleanly."""

from __future__ import annotations

import os
import subprocess
from typing import TYPE_CHECKING

import changelog
import pytest

if TYPE_CHECKING:
    from pathlib import Path

CHANGELOG = "# Changelog\n\n## Unreleased\n\nLead line.\n\n## 0.0.1\n\n- Older entry.\n"


def write(root: Path, name: str, text: str) -> None:
    (root / "changelog.d").mkdir(exist_ok=True)
    (root / "changelog.d" / name).write_text(text, encoding="utf-8")


def test_render_orders_security_first_then_newest_id_then_name(tmp_path: Path) -> None:
    write(tmp_path, "5-ana.md", "five")
    write(tmp_path, "12-bo.md", "twelve")
    write(tmp_path, "legacy-02.md", "legacy two")
    write(tmp_path, "legacy-01.md", "legacy one")
    write(tmp_path, "3-cy.security.md", "Security: three")
    write(tmp_path, "README.md", "not a fragment")
    fragments, findings = changelog.load(tmp_path)
    assert findings == []
    assert changelog.render(fragments) == "- Security: three\n- twelve\n- five\n- legacy one\n- legacy two\n"


def test_continuation_lines_are_indented_and_blank_free(tmp_path: Path) -> None:
    write(tmp_path, "1-a.md", "first line\nsecond `code` line\n  nested\n")
    fragments, _ = changelog.load(tmp_path)
    assert changelog.render(fragments) == "- first line\n  second `code` line\n    nested\n"


@pytest.mark.parametrize(
    ("name", "text", "needle"),
    [
        ("Bad_Name.md", "x", "name must be lowercase"),
        ("1-a.txt", "x", "name must be lowercase"),
        ("1-a.md", "\n", "empty"),
        ("1-a.md", "- bullet", "leading bullet"),
        ("1-a.md", "one\n\ntwo", "blank line"),
        ("1-a.md", "trailing \n", "trailing whitespace"),
        ("1-a.md", "tab\there", "trailing whitespace"),
    ],
)
def test_check_reports_malformed_fragments(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], name: str, text: str, needle: str
) -> None:
    write(tmp_path, name, text)
    assert changelog.main(["check"], root=tmp_path) == 1
    assert needle in capsys.readouterr().err


def test_check_reports_a_duplicate_entry(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    write(tmp_path, "1-a.md", "same")
    write(tmp_path, "2-b.md", "same")
    assert changelog.main(["check"], root=tmp_path) == 1
    assert "already exists in 1-a.md" in capsys.readouterr().err


def test_check_passes_without_a_directory(tmp_path: Path) -> None:
    assert changelog.main(["check"], root=tmp_path) == 0


def test_release_previews_by_default_and_applies_on_request(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "CHANGELOG.md").write_text(CHANGELOG, encoding="utf-8")
    write(tmp_path, "2-b.md", "second")
    write(tmp_path, "1-a.md", "first")
    assert changelog.main(["release", "0.1.0"], root=tmp_path) == 0
    assert capsys.readouterr().out == "## 0.1.0\n\n- second\n- first\n"
    assert (tmp_path / "CHANGELOG.md").read_text(encoding="utf-8") == CHANGELOG
    assert (tmp_path / "changelog.d" / "1-a.md").exists()

    assert changelog.main(["release", "0.1.0", "--apply"], root=tmp_path) == 0
    expected = CHANGELOG.replace("## 0.0.1", "## 0.1.0\n\n- second\n- first\n\n## 0.0.1")
    assert (tmp_path / "CHANGELOG.md").read_text(encoding="utf-8") == expected
    assert not list((tmp_path / "changelog.d").iterdir())


def test_release_appends_when_unreleased_is_last(tmp_path: Path) -> None:
    (tmp_path / "CHANGELOG.md").write_text("# Changelog\n\n## Unreleased\n\nLead.\n", encoding="utf-8")
    write(tmp_path, "1-a.md", "first")
    assert changelog.main(["release", "1.0.0", "--apply"], root=tmp_path) == 0
    assert (tmp_path / "CHANGELOG.md").read_text(encoding="utf-8") == (
        "# Changelog\n\n## Unreleased\n\nLead.\n\n## 1.0.0\n\n- first\n"
    )


@pytest.mark.parametrize(
    ("version", "needle"),
    [("one", "not a version"), ("0.0.1", "already has")],
)
def test_release_refuses_bad_versions(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], version: str, needle: str
) -> None:
    (tmp_path / "CHANGELOG.md").write_text(CHANGELOG, encoding="utf-8")
    write(tmp_path, "1-a.md", "first")
    assert changelog.main(["release", version, "--apply"], root=tmp_path) == 1
    assert needle in capsys.readouterr().err
    assert (tmp_path / "changelog.d" / "1-a.md").exists()


def test_release_refuses_without_fragments(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "CHANGELOG.md").write_text(CHANGELOG, encoding="utf-8")
    assert changelog.main(["release", "0.1.0"], root=tmp_path) == 1
    assert "no fragments" in capsys.readouterr().err


def git(root: Path, *args: str) -> None:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_SYSTEM=os.devnull, GIT_CONFIG_NOSYSTEM="1")
    command = ["git", "-c", "user.name=t", "-c", "user.email=t@example.test", "-c", "commit.gpgsign=false", *args]
    subprocess.run(command, cwd=root, env=env, check=True, capture_output=True)


def test_fragments_added_on_two_branches_merge_without_conflict(tmp_path: Path) -> None:
    git(tmp_path, "init", "-q", "-b", "main")
    write(tmp_path, "1-base.md", "base entry")
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-q", "-m", "base")
    for number, name in ((2, "left"), (3, "right")):
        git(tmp_path, "switch", "-q", "-c", name, "main")
        write(tmp_path, f"{number}-{name}.md", f"{name} entry")
        git(tmp_path, "add", "-A")
        git(tmp_path, "commit", "-q", "-m", name)
    git(tmp_path, "switch", "-q", "main")
    git(tmp_path, "merge", "-q", "--no-ff", "-m", "merge left", "left")
    git(tmp_path, "merge", "-q", "--no-ff", "-m", "merge right", "right")  # check=True: a conflict raises
    fragments, findings = changelog.load(tmp_path)
    assert findings == []
    assert changelog.render(fragments) == "- right entry\n- left entry\n- base entry\n"
