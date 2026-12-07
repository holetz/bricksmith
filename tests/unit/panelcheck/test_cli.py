"""``panel check`` over synthetic projects: applicability, one JSON report and the strict exit."""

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


def _run(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, dict[str, object]]:
    code = main(["panel", "check", "--json", *argv])
    return code, json.loads(capsys.readouterr().out)


def test_one_report_covers_the_fidelity_sheet_and_a_report_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _project(tmp_path)
    report = tmp_path / "report.json"
    report.write_text('[{"id": "a"}, {"id": "b"}]', encoding="utf-8")
    code, payload = _run(capsys, "--project", str(root), "--report-file", str(report))
    assert code == EXIT_OK
    assert {check["validator"] for check in payload["checks"]} == {"fidelity", "report-file references"}  # type: ignore[attr-defined]
    assert payload["counts"] == {"passed": 2, "failed": 0, "not_verified": 0}


def test_a_failing_validator_exits_with_the_validation_code(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = _project(tmp_path, built="")
    code, payload = _run(capsys, "--project", str(root))
    assert code == EXIT_VALIDATION
    assert payload["counts"]["failed"] == 1  # type: ignore[index]


def test_not_verified_never_maps_to_zero_in_strict_mode(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = _project(tmp_path)
    contract = tmp_path / "contract.toml"
    contract.write_text("version = 1\n", encoding="utf-8")
    args = ("--project", str(root), "--numbers-contract", str(contract))
    code, payload = _run(capsys, *args)
    assert code == EXIT_OK
    assert payload["counts"]["not_verified"] == 1  # type: ignore[index]
    code, payload = _run(capsys, *args, "--strict")
    assert code == EXIT_CONFIG
    assert payload["ok"] is False


def test_a_missing_named_sheet_is_not_verified_and_a_missing_default_is_not_applicable(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, payload = _run(capsys, "--project", str(tmp_path), "--sheet", "nope.toml")
    assert code == EXIT_OK
    assert payload["counts"]["not_verified"] == 1  # type: ignore[index]
    code, payload = _run(capsys, "--project", str(tmp_path))
    assert code == EXIT_CONFIG
    assert payload["checks"] == []


def test_report_file_options_select_the_validators(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    report = tmp_path / "r.json"
    report.write_text('[{"id": "a"}, {"id": "a"}]', encoding="utf-8")
    other = tmp_path / "o.json"
    other.write_text("[]", encoding="utf-8")
    code, payload = _run(capsys, "--project", str(tmp_path), "--report-file", str(report), "--against", str(other))
    assert code == EXIT_VALIDATION
    assert {check["validator"] for check in payload["checks"]} == {  # type: ignore[attr-defined]
        "report-file references",
        "report-file parity",
    }


def test_text_output_lists_each_check(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = _project(tmp_path, built="")
    assert main(["panel", "check", "--project", str(root)]) == EXIT_VALIDATION
    out = capsys.readouterr().out
    assert "failed: fidelity" in out
    assert "panel check:" in out
