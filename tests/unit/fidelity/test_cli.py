"""The ``fidelity check`` command over synthetic projects: exit codes, JSON and loading."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from bricksmith.cli.main import main
from bricksmith.errors import EXIT_CONFIG, EXIT_OK, EXIT_VALIDATION

if TYPE_CHECKING:
    from pathlib import Path

    import pytest

DASHBOARD = """
from bricksmith.dashboards import Counter, Dashboard, Dataset, Page, Place

board = Dashboard(
    datasets=(Dataset(name="d", sql="SELECT 1", columns=("total",)),),
    pages=(
        Page(name="p", title="P", items=(Place(Counter(dataset="d", column="total", title="Revenue"), 0, 0, 2, 2),)),
    ),
)
"""
SHEET = 'version = 1\ndashboard = "board.py"\n\n[[element]]\nrequested = "Total revenue"\nbuilt = "{built}"\n'


def _project(tmp_path: Path, built: str = "p/Revenue") -> Path:
    (tmp_path / "board.py").write_text(DASHBOARD, encoding="utf-8")
    (tmp_path / "fidelity.toml").write_text(SHEET.replace("{built}", built), encoding="utf-8")
    return tmp_path


def test_matching_sheet_exits_ok(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = _project(tmp_path)
    assert main(["fidelity", "check", "--json", "--project", str(root)]) == EXIT_OK
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["verdict"] == "passed"


def test_unmapped_request_exits_with_validation_code(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = _project(tmp_path, built="")
    assert main(["fidelity", "check", "--json", "--project", str(root)]) == EXIT_VALIDATION
    payload = json.loads(capsys.readouterr().out)
    assert "fidelity.unmapped" in {item["rule"] for item in payload["findings"]}


def test_text_output_lists_findings(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = _project(tmp_path, built="p/Other")
    assert main(["fidelity", "check", "--project", str(root)]) == EXIT_VALIDATION
    assert "fidelity.unknown_built" in capsys.readouterr().out


def test_missing_sheet_is_a_configuration_error(tmp_path: Path) -> None:
    assert main(["fidelity", "check", "--project", str(tmp_path)]) == EXIT_CONFIG


def test_dashboard_outside_the_project_is_a_configuration_error(tmp_path: Path) -> None:
    root = _project(tmp_path)
    sheet = root / "fidelity.toml"
    sheet.write_text(sheet.read_text(encoding="utf-8").replace("board.py", "../board.py"), encoding="utf-8")
    assert main(["fidelity", "check", "--project", str(root)]) == EXIT_CONFIG


def test_dashboard_import_failure_is_a_configuration_error(tmp_path: Path) -> None:
    root = _project(tmp_path)
    (root / "board.py").write_text("raise RuntimeError('boom')\n", encoding="utf-8")
    assert main(["fidelity", "check", "--project", str(root)]) == EXIT_CONFIG
