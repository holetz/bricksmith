"""``bricksmith quality numbers``: the gate exit code, the stored evidence and the report file."""

# ruff: noqa: PT018 - dense assertions in synthetic tests

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from bricksmith.cli.main import main
from bricksmith.quality import NumbersEvidence
from bricksmith.quality import cli as quality_cli

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

    import pytest

CONTRACT = """
name = "kpis"

[[measure]]
name = "orders"
periods = ["2026-03"]

[measure.published]
tables = { panel = "main.serve.kpi_panel" }
query = "SELECT period, orders AS value FROM {panel} WHERE period IN ({periods})"

[measure.check]
tables = { src = "main.raw.orders" }
query = "SELECT period, count(*) AS value FROM {src} WHERE period IN ({periods}) GROUP BY period"
"""


class FakeSource:
    """Fixed versions; the published and check rows are picked by the table each query reads."""

    def __init__(self, versions: Mapping[str, int | None], published: float, check: float) -> None:
        self.versions = dict(versions)
        self.values = {"kpi_panel": published, "orders": check}

    def version(self, table: str) -> int | None:
        return self.versions.get(table)

    def rows(self, sql: str) -> Sequence[Mapping[str, object]]:
        name = "kpi_panel" if "kpi_panel" in sql else "orders"
        return [{"period": "2026-03", "value": self.values[name]}]


PINNED = {"main.serve.kpi_panel": 4, "main.raw.orders": 9}


def _run(monkeypatch: pytest.MonkeyPatch, source: FakeSource, argv: list[str]) -> int:
    monkeypatch.setattr(quality_cli, "_numbers_source", lambda _args: source)
    return main(["quality", "numbers", *argv])


def test_numbers_passes_stores_evidence_and_writes_the_report(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    contract = tmp_path / "numbers.toml"
    contract.write_text(CONTRACT, encoding="utf-8")
    report_out, evidence_dir = tmp_path / "report.json", tmp_path / "evidence"
    argv = ["--contract", str(contract), "--evidence-dir", str(evidence_dir), "--report-out", str(report_out)]
    assert _run(monkeypatch, FakeSource(PINNED, 42, 42), [*argv, "--json"]) == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed["report"]["verdict"] == "pass" and json.loads(report_out.read_text()) == printed["report"]
    stored = json.loads((tmp_path / printed["evidence_path"]).read_text(encoding="utf-8"))
    assert NumbersEvidence.from_dict(stored).fingerprint == printed["evidence"]["fingerprint"]
    assert stored["measures"][0]["pins"] == {"check": {"main.raw.orders": 9}, "published": {"main.serve.kpi_panel": 4}}


def test_numbers_fails_outside_tolerance_and_names_the_versions(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    contract = tmp_path / "numbers.json"
    contract.write_text(
        json.dumps(
            {
                "name": "kpis",
                "measures": [
                    {
                        "name": "orders",
                        "periods": ["2026-03"],
                        "published": {"tables": {"p": "main.serve.kpi_panel"}, "query": "SELECT * FROM {p}"},
                        "check": {"tables": {"s": "main.raw.orders"}, "query": "SELECT * FROM {s}"},
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    assert _run(monkeypatch, FakeSource(PINNED, 42, 41), ["--contract", str(contract)]) == 4
    out = capsys.readouterr().out
    assert "orders: failed" in out and "main.serve.kpi_panel@v4" in out and "main.raw.orders@v9" in out


def test_numbers_not_verified_fails_unless_allowed(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    contract = tmp_path / "numbers.toml"
    contract.write_text(CONTRACT, encoding="utf-8")
    view = FakeSource({"main.serve.kpi_panel": None, "main.raw.orders": 9}, 42, 42)
    assert _run(monkeypatch, view, ["--contract", str(contract)]) == 4
    assert "orders: unavailable" in capsys.readouterr().out
    assert _run(monkeypatch, view, ["--contract", str(contract), "--allow-unavailable", "--json"]) == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed["report"]["checks"][0]["status"] == "unavailable" and printed["evidence_path"] is None


def test_a_bad_contract_is_a_validation_error(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    contract = tmp_path / "numbers.toml"
    contract.write_text(CONTRACT.replace("{panel} WHERE", "{nope} WHERE"), encoding="utf-8")
    assert _run(monkeypatch, FakeSource(PINNED, 1, 1), ["--contract", str(contract)]) == 4
    assert "unknown placeholder" in capsys.readouterr().err
