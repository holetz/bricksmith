"""The ``consumption check`` command over synthetic projects: exit codes, JSON and loading."""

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
    datasets=(Dataset(name="d", sql="{sql}", columns=("total",)),),
    pages=(Page(name="p", title="P", items=(Place(Counter(dataset="d", column="total", title="T"), 0, 0, 2, 2),)),),
)
"""
SPACE = """
from bricksmith.dab.genie import GenieSpaceSpec, TableSource

space = GenieSpaceSpec(key="s", title="S", warehouse_id="w", sources=({sources}))
"""
GOVERNANCE = """
version = 1

[[resource]]
object = "serve"
kind = "catalog"
grants = [{ principal = "analysts", privileges = ["SELECT"] }]
"""


def _project(tmp_path: Path, sql: str, toml_extra: str = "", sources: str = "") -> Path:
    root = tmp_path / "project"
    root.mkdir()
    (root / "board.py").write_text(DASHBOARD.replace("{sql}", sql), encoding="utf-8")
    (root / "space.py").write_text(SPACE.replace("{sources}", sources), encoding="utf-8")
    (root / "governance.toml").write_text(GOVERNANCE, encoding="utf-8")
    (root / "bricksmith.toml").write_text(
        '[bundle]\ngenie_spaces = ["space.py"]\n\n[consumption]\ndashboards = ["board.py"]\n'
        'governance = "governance.toml"\n\n[consumption.dashboard]\nscopes = ["serve.panels"]\n'
        'readers = ["analysts"]\n\n[consumption.genie_space]\nscopes = ["serve.panels"]\n' + toml_extra,
        encoding="utf-8",
    )
    return root


def test_clean_project_exits_ok(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = _project(tmp_path, "SELECT total FROM serve.panels.t", sources='TableSource(identifier="serve.panels.a.b"),')
    assert main(["consumption", "check", "--json", "--project", str(root)]) == EXIT_OK
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["counts"] == {"passed": 3, "failed": 0, "not_verified": 0}


def test_dataset_outside_scope_exits_with_validation_code(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = _project(tmp_path, "SELECT total FROM raw.sales.t")
    assert main(["consumption", "check", "--json", "--project", str(root)]) == EXIT_VALIDATION
    payload = json.loads(capsys.readouterr().out)
    failed = [item for item in payload["verdicts"] if item["verdict"] == "failed"]
    assert failed[0]["consumer"] == "board.py:board"
    assert failed[0]["findings"][0]["rule"] == "consumption.out_of_scope"


def test_joining_dataset_fails(tmp_path: Path) -> None:
    root = _project(tmp_path, "SELECT a.total FROM serve.panels.a a JOIN serve.panels.b b ON a.k = b.k")
    assert main(["consumption", "check", "--project", str(root)]) == EXIT_VALIDATION


def test_genie_task_source_is_not_verified(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = _project(tmp_path, "SELECT total FROM serve.panels.t", sources='TableSource(task="orders"),')
    assert main(["consumption", "check", "--json", "--project", str(root)]) == EXIT_OK
    payload = json.loads(capsys.readouterr().out)
    assert payload["counts"]["not_verified"] == 1


def test_unresolved_read_fails_as_not_verified(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = _project(tmp_path, "SELECT total FROM read_files('/Volumes/main/raw/x')")
    assert main(["consumption", "check", "--json", "--project", str(root)]) == EXIT_VALIDATION
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert payload["counts"]["failed"] == 0
    (board,) = [item for item in payload["verdicts"] if item["consumer"] == "board.py:board"]
    assert board["verdict"] == "not_verified"
    assert board["unresolved"] == ["dataset 'd' reads read_files(...), which the check cannot resolve offline"]


def test_unmet_reader_fails(tmp_path: Path) -> None:
    root = _project(tmp_path, "SELECT total FROM serve.panels.t")
    toml = root / "bricksmith.toml"
    toml.write_text(toml.read_text(encoding="utf-8").replace('"analysts"', '"guests"'), encoding="utf-8")
    assert main(["consumption", "check", "--project", str(root)]) == EXIT_VALIDATION


def test_no_consumption_table_is_a_configuration_error(tmp_path: Path) -> None:
    (tmp_path / "bricksmith.toml").write_text("[hygiene]\n", encoding="utf-8")
    assert main(["consumption", "check", "--project", str(tmp_path)]) == EXIT_CONFIG


def test_dashboard_import_failure_is_a_configuration_error(tmp_path: Path) -> None:
    root = _project(tmp_path, "SELECT total FROM serve.panels.t")
    (root / "board.py").write_text("raise RuntimeError('boom')\n", encoding="utf-8")
    assert main(["consumption", "check", "--project", str(root)]) == EXIT_CONFIG
