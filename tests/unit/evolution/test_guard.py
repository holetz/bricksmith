"""The guard compares declared column snapshots between a git base ref and the working tree."""

from __future__ import annotations

import json
import os
import subprocess
import textwrap
from typing import TYPE_CHECKING

import pytest

from bricksmith.cli.main import main
from bricksmith.errors import ValidationError
from bricksmith.evolution import guard

if TYPE_CHECKING:
    from pathlib import Path

ENV = {
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@example.invalid",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@example.invalid",
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_SYSTEM": os.devnull,
}


def git(root: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, env={**os.environ, **ENV})


def task(root: Path, *, schema: str, extra: str = "", name: str = "orders") -> None:
    path = root / "catalogs/main/sales" / f"{name}.py"
    path.parent.mkdir(parents=True, exist_ok=True)
    body = f"""
        from bricksmith.tasks import OverwriteTable

        class {name.title()}(OverwriteTable):
            schema = {schema}
            {extra}
    """
    path.write_text(textwrap.dedent(body), encoding="utf-8")


def two_commits(tmp_path: Path, before: str, after: str, extra: str = "") -> Path:
    """Commit ``before``, then leave ``after`` committed on top; the base is ``HEAD~1``."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    git(tmp_path, "init", "-q")
    task(tmp_path, schema=before)
    git(tmp_path, "add", "-A")
    git(tmp_path, "-c", "core.hooksPath=/dev/null", "commit", "-q", "-m", "one")
    task(tmp_path, schema=after, extra=extra)
    git(tmp_path, "add", "-A")
    git(tmp_path, "-c", "core.hooksPath=/dev/null", "commit", "-q", "--allow-empty", "-m", "two")
    return tmp_path


BASE = '{"id": "bigint", "amount": "int", "note": "string"}'


def kinds(report: object) -> list[tuple[str, str]]:
    return [(v.kind, v.path) for v in report.violations]  # type: ignore[attr-defined]


def test_a_dropped_column_fails(tmp_path: Path) -> None:
    root = two_commits(tmp_path, BASE, '{"id": "bigint", "amount": "int"}')
    report = guard(root, "HEAD~1")
    assert not report.ok
    assert kinds(report) == [("dropped_column", "note")]
    assert report.compared == ("main.sales.orders",)


def test_an_undeclared_rename_fails_as_a_drop(tmp_path: Path) -> None:
    root = two_commits(tmp_path, BASE, '{"id": "bigint", "amount": "int", "remark": "string"}')
    assert kinds(guard(root, "HEAD~1")) == [("dropped_column", "note")]


def test_a_declared_rename_passes(tmp_path: Path) -> None:
    root = two_commits(
        tmp_path,
        BASE,
        '{"id": "bigint", "amount": "int", "remark": "string"}',
        'evolution = {"renames": {"note": "remark"}}',
    )
    assert guard(root, "HEAD~1").ok


def test_widening_and_added_columns_pass(tmp_path: Path) -> None:
    root = two_commits(tmp_path, BASE, '{"id": "bigint", "amount": "bigint", "note": "string", "extra": "date"}')
    assert guard(root, "HEAD~1").ok


def test_narrowing_and_incompatible_types_fail(tmp_path: Path) -> None:
    root = two_commits(tmp_path, BASE, '{"id": "int", "amount": "string", "note": "string"}')
    assert sorted(kinds(guard(root, "HEAD~1"))) == [("retyped_column", "amount"), ("retyped_column", "id")]


def test_declared_policy_allows_a_drop_and_a_narrowing(tmp_path: Path) -> None:
    root = two_commits(
        tmp_path,
        BASE,
        '{"id": "int", "amount": "int"}',
        'evolution = {"destructive": True, "narrowing": "checked"}',
    )
    assert guard(root, "HEAD~1").ok


def test_a_stale_rename_is_reported(tmp_path: Path) -> None:
    root = two_commits(tmp_path, BASE, BASE, 'evolution = {"renames": {"ghost": "other"}}')
    assert kinds(guard(root, "HEAD~1")) == [("invalid_rename", "")]


def test_a_removed_table_is_informational(tmp_path: Path) -> None:
    root = two_commits(tmp_path, BASE, BASE)
    task(root, schema=BASE, name="extra")
    git(root, "add", "-A")
    git(root, "-c", "core.hooksPath=/dev/null", "commit", "-q", "-m", "three")
    (root / "catalogs/main/sales/extra.py").unlink()
    report = guard(root, "HEAD")
    assert report.ok
    assert report.removed_tables == ("main.sales.extra",)


def test_uncommitted_working_tree_changes_count(tmp_path: Path) -> None:
    root = two_commits(tmp_path, BASE, BASE)
    task(root, schema='{"id": "bigint"}')
    assert [v.path for v in guard(root, "HEAD").violations] == ["amount", "note"]


def test_a_project_in_a_subdirectory(tmp_path: Path) -> None:
    project = tmp_path / "repo" / "pkg"
    project.mkdir(parents=True)
    git(project, "init", "-q")
    task(project, schema=BASE)
    git(project, "add", "-A")
    git(project, "-c", "core.hooksPath=/dev/null", "commit", "-q", "-m", "one")
    task(project, schema='{"id": "bigint"}')
    assert [v.path for v in guard(project, "HEAD").violations] == ["amount", "note"]


def test_a_bad_ref_is_a_validation_error(tmp_path: Path) -> None:
    root = two_commits(tmp_path, BASE, BASE)
    with pytest.raises(ValidationError):
        guard(root, "no-such-ref")
    with pytest.raises(ValidationError, match="invalid base ref"):
        guard(root, "--output=x")


def test_the_command_exits_4_on_a_violation_and_cleans_up(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    root = two_commits(tmp_path / "repo", BASE, '{"id": "bigint"}')
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    monkeypatch.setenv("TMPDIR", str(scratch))
    monkeypatch.setattr("tempfile.tempdir", None)
    assert main(["schema", "guard", "--base", "HEAD~1", "--project", str(root), "--json"]) == 4
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert {v["path"] for v in payload["violations"]} == {"amount", "note"}
    assert list(scratch.iterdir()) == []
    task(root, schema=BASE)
    assert main(["schema", "guard", "--base", "HEAD", "--project", str(root)]) == 0
    assert "ok" in capsys.readouterr().out
