"""The ``hygiene check`` command: exit codes, JSON output and flag overrides."""

from __future__ import annotations

import json
import subprocess
from typing import TYPE_CHECKING

from bricksmith.cli.main import main
from bricksmith.errors import EXIT_CONFIG, EXIT_OK, EXIT_VALIDATION

if TYPE_CHECKING:
    from pathlib import Path

    import pytest


def _project(tmp_path: Path) -> Path:
    root = tmp_path / "project"
    (root / "catalogs").mkdir(parents=True)
    (root / "catalogs" / "task.py").write_text("X = 1\n", encoding="utf-8")
    (root / "bricksmith.toml").write_text('[hygiene]\nfolders = ["catalogs"]\n', encoding="utf-8")
    git = ["git", "-c", "user.name=test", "-c", "user.email=test@example.com"]
    for args in (["init", "-q"], ["add", "-A"], ["commit", "-qm", "fixture"]):
        subprocess.run([*git, *args], cwd=root, check=True, capture_output=True)
    return root


def test_clean_project_exits_ok(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = _project(tmp_path)
    assert main(["hygiene", "check", "--json", "--project", str(root)]) == EXIT_OK
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["folders"] == ["catalogs"]


def test_violation_exits_with_validation_code(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = _project(tmp_path)
    code = main(["hygiene", "check", "--json", "--project", str(root), "--max-file-bytes", "2"])
    assert code == EXIT_VALIDATION
    findings = json.loads(capsys.readouterr().out)["findings"]
    assert {finding["rule"] for finding in findings} == {"file_too_large"}


def test_folder_flag_overrides_the_declaration(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = _project(tmp_path)
    assert main(["hygiene", "check", "--project", str(root), "--folder", "src"]) == EXIT_VALIDATION
    assert "undeclared_folder: catalogs" in capsys.readouterr().out


def test_not_a_work_tree_exits_with_config_code(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["hygiene", "check", "--project", str(tmp_path)]) == EXIT_CONFIG
    assert "not a git work tree" in capsys.readouterr().err
