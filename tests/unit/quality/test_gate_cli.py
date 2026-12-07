"""``bricksmith quality gate``: per-table verdicts, the report file and the held exit code."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from bricksmith.cli.main import main
from bricksmith.quality import cli as quality_cli
from bricksmith.quality.publication_gate import GateReport, Light

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

    import pytest

DECLARATION = """
name = "sales"

[[gate]]
name = "orders"
tables = ["core.sales.orders"]
stability = "green"

[[gate.check]]
kind = "nullability"
columns = ["id"]
"""


class FakeSource:
    def __init__(self, rows: list[dict[str, Any]], light: Light) -> None:
        self.rows_by_name = {"core.sales_staging.orders": rows}
        self._light = light
        self.read: list[str] = []

    def data(self, table: str) -> Any:  # noqa: ANN401
        self.read.append(table)
        return self.rows_by_name.get(table)

    def light(self, _dataset: str) -> Light:
        return self._light

    def version(self, _table: str) -> int | None:
        return None

    def rows(self, _sql: str) -> Sequence[Mapping[str, object]]:
        return []


def _run(monkeypatch: pytest.MonkeyPatch, source: FakeSource, argv: list[str]) -> int:
    monkeypatch.setattr(quality_cli, "_gate_sources", lambda _args: (source, source))
    return main(["quality", "gate", *argv])


def test_a_passing_gate_exits_zero_and_reads_the_staging_name_from_the_rule(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    declaration = tmp_path / "gate.toml"
    declaration.write_text(DECLARATION, encoding="utf-8")
    report_out = tmp_path / "report.json"
    source = FakeSource([{"id": 1}], Light("green", "2026-03"))
    argv = ["--declaration", str(declaration), "--project", str(tmp_path), "--report-out", str(report_out), "--json"]
    assert _run(monkeypatch, source, argv) == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed["verdict"] == "publishable"
    assert printed["verdicts"][0]["staged"] == "core.sales_staging.orders"
    assert GateReport.from_dict(json.loads(report_out.read_text())).fingerprint == printed["fingerprint"]
    assert source.read == ["core.sales_staging.orders"]


def test_a_failing_check_holds_with_exit_four(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    declaration = tmp_path / "gate.toml"
    declaration.write_text(DECLARATION, encoding="utf-8")
    source = FakeSource([{"id": None}], Light("green", "p"))
    argv = ["--declaration", str(declaration), "--output", "core.sales.orders=core.sales_staging.orders"]
    assert _run(monkeypatch, source, argv) == 4
    assert "HELD" in capsys.readouterr().out


def test_not_verified_holds_unless_allowed(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    declaration = tmp_path / "gate.toml"
    declaration.write_text(DECLARATION, encoding="utf-8")
    source = FakeSource([{"id": 1}], Light(None, reason="no stability results stored"))
    argv = ["--declaration", str(declaration), "--project", str(tmp_path)]
    assert _run(monkeypatch, source, argv) == 4
    assert "not_verified" in capsys.readouterr().out
    assert _run(monkeypatch, source, [*argv, "--allow-unverified", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["verdicts"][0]["status"] == "not_verified"


def test_a_malformed_output_pair_is_refused(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    declaration = tmp_path / "gate.toml"
    declaration.write_text(DECLARATION, encoding="utf-8")
    source = FakeSource([], Light("green", "p"))
    assert _run(monkeypatch, source, ["--declaration", str(declaration), "--output", "oops"]) != 0
