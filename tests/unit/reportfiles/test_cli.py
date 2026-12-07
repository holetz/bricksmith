"""The ``report-file`` command group: exit codes and JSON for each verdict."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from bricksmith.cli.main import main
from bricksmith.errors import EXIT_CONFIG, EXIT_OK, EXIT_VALIDATION

if TYPE_CHECKING:
    from pathlib import Path

    import pytest


def _write(path: Path, content: object) -> str:
    path.write_text(json.dumps(content), encoding="utf-8")
    return str(path)


def test_schema_exit_codes(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    schema = _write(tmp_path / "s.json", {"type": "object", "required": ["id"]})
    good = _write(tmp_path / "g.json", {"id": 1})
    bad = _write(tmp_path / "b.json", {})
    assert main(["report-file", "schema", good, "--schema", schema, "--json"]) == EXIT_OK
    assert json.loads(capsys.readouterr().out)["verdict"] == "passed"
    assert main(["report-file", "schema", bad, "--schema", schema]) == EXIT_VALIDATION
    assert main(["report-file", "schema", good, "--schema", str(tmp_path / "absent.json")]) == EXIT_CONFIG


def test_references_and_not_verified_output(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    dup = _write(tmp_path / "d.json", [{"id": "a"}, {"id": "a"}])
    assert main(["report-file", "references", dup]) == EXIT_VALIDATION
    assert "report_file.duplicate_reference" in capsys.readouterr().out
    assert main(["report-file", "references", str(tmp_path / "gone.json"), "--json"]) == EXIT_CONFIG
    payload = json.loads(capsys.readouterr().out)
    assert payload["verdict"] == "not_verified"
    assert payload["reasons"]


def test_fields_and_parity(tmp_path: Path) -> None:
    model = _write(tmp_path / "m.json", {"sales": ["amount"]})
    report = _write(tmp_path / "r.json", {"entity": "sales", "field": "amount", "stamp": 1})
    other = _write(tmp_path / "o.json", {"entity": "sales", "field": "amount", "stamp": 2})
    assert main(["report-file", "fields", report, "--model", model]) == EXIT_OK
    assert main(["report-file", "fields", report, "--model", model, "--field-key", "stamp"]) == EXIT_CONFIG
    assert main(["report-file", "parity", report, "--against", other]) == EXIT_VALIDATION
    assert main(["report-file", "parity", report, "--against", other, "--ignore", "stamp"]) == EXIT_OK
