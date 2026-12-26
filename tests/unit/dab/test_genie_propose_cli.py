"""``bricksmith bundle genie-propose``: offline proposals from triage, preview by default, ``--apply`` writes."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.cli.main import main
from bricksmith.dab.genie import load_specs
from bricksmith.dab.jobs import Findings

if TYPE_CHECKING:
    from pathlib import Path

SPACES = """
from bricksmith.dab.genie import Benchmark, GenieSpaceSpec

SALES = GenieSpaceSpec(
    key="sales",
    title="Sales",
    warehouse_id="w1",
    benchmarks=(
        Benchmark("How many orders?", "SELECT COUNT(*) FROM shop.sales.orders"),
    ),
)
"""
SQL = "SELECT region, SUM(amount) FROM shop.sales.orders GROUP BY region"


def triage_row(message: str, **over: Any) -> dict[str, Any]:  # noqa: ANN401 - one row's values
    row = {"at": "2026-01-01T10:00:00+00:00", "space": "sp1", "conversation": "c1", "message": message,
           "class": "join", "decision": "fix", "note": "", "spec": "", "by": "r", "question": "Revenue by region?",
           "sql": SQL, "instruction": ""}  # fmt: skip
    return {**row, **over}


def lines(path: Path, rows: list[dict[str, Any]]) -> str:
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    return str(path)


@pytest.fixture
def genie_propose_cli_project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for key in ("BRICKSMITH_TARGET", "BRICKSMITH_TEST_ENV", "DATABRICKS_HOST", "DATABRICKS_CONFIG_PROFILE"):
        monkeypatch.delenv(key, raising=False)
    (tmp_path / "genie").mkdir()
    (tmp_path / "genie" / "sales.py").write_text(SPACES, encoding="utf-8")
    toml = '[bundle]\ngenie_spaces = ["genie/sales.py"]\n[portal.genie]\ntriage_path = "logs/triage.jsonl"\n'
    (tmp_path / "bricksmith.toml").write_text(toml, encoding="utf-8")
    (tmp_path / "logs").mkdir()
    lines(tmp_path / "logs" / "triage.jsonl", [triage_row("m1")])
    return tmp_path


def run(capsys: pytest.CaptureFixture[str], genie_propose_cli_project: Path, *argv: str) -> tuple[int, dict[str, Any]]:
    code = main(
        [
            "bundle",
            "genie-propose",
            "sales",
            "--space-id",
            "sp1",
            "--project",
            str(genie_propose_cli_project),
            "--json",
            *argv,
        ]
    )
    return code, json.loads(capsys.readouterr().out)


def declared(genie_propose_cli_project: Path) -> list[str]:
    findings = Findings()
    spec = load_specs(genie_propose_cli_project, ["genie/sales.py"], findings)[0]
    return [item.question for item in spec.benchmarks]


def test_preview_proposes_a_benchmark_from_the_corrected_sql_and_writes_nothing(
    genie_propose_cli_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    before = (genie_propose_cli_project / "genie" / "sales.py").read_text(encoding="utf-8")
    code, payload = run(capsys, genie_propose_cli_project)
    assert code == 0
    assert payload["applied"] is False
    assert payload["declaration"] == "genie/sales.py"
    assert [(p["kind"], p["value"]["sql"]) for p in payload["proposals"]] == [("benchmark", SQL), ("example", SQL)]
    assert (genie_propose_cli_project / "genie" / "sales.py").read_text(encoding="utf-8") == before


def test_apply_writes_the_declaration_and_a_second_run_proposes_nothing(
    genie_propose_cli_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, payload = run(capsys, genie_propose_cli_project, "--apply")
    assert (code, payload["applied"]) == (0, True)
    assert declared(genie_propose_cli_project) == ["How many orders?", "Revenue by region?"]
    code, payload = run(capsys, genie_propose_cli_project, "--apply")
    assert (code, payload["applied"], payload["proposals"]) == (0, False, [])


def test_feedback_table_rows_are_a_source_too(
    genie_propose_cli_project: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    table = [{"space_id": "sp1", "message_id": "m9", "source": "triage", "triage_class": "business-logic",
              "decision": "fix", "recorded_at": "2026-01-01T10:00:00Z", "question": "Margin?",
              "corrected_sql": "SELECT 1", "instruction": "Margin is net of returns."}]  # fmt: skip
    code, payload = run(capsys, genie_propose_cli_project, "--feedback", lines(tmp_path / "feedback.jsonl", table))
    assert code == 0
    assert [p["kind"] for p in payload["proposals"]] == ["benchmark", "instruction"]


def test_the_thumbs_down_backlog_breaches_the_service_level(
    genie_propose_cli_project: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    old = (datetime.now(UTC) - timedelta(days=10)).isoformat()
    messages = [
        {"space_id": "sp1", "message_id": "m1", "rating": "negative", "created_at": old},
        {"space_id": "sp1", "message_id": "m2", "rating": "negative", "created_at": old},
        {"space_id": "sp2", "message_id": "m3", "rating": "negative", "created_at": old},
    ]
    rows = lines(tmp_path / "messages.jsonl", messages)
    code, payload = run(capsys, genie_propose_cli_project, "--messages", rows, "--max-age-days", "7")
    assert code == 4
    assert [(b["space_id"], b["open"], b["over_limit"]) for b in payload["backlog"]] == [("sp1", 1, 1)]
    code, _ = run(capsys, genie_propose_cli_project, "--messages", rows)
    assert code == 0


def test_usage_errors(genie_propose_cli_project: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    base = ["bundle", "genie-propose", "sales", "--space-id", "sp1", "--project", str(genie_propose_cli_project)]
    assert main([*base, "--max-age-days", "3"]) == 2
    assert main([*base, "--triage", "a.jsonl", "--feedback", "b.jsonl"]) == 2
    assert main([*base, "--triage", str(tmp_path / "missing.jsonl")]) == 2
    (genie_propose_cli_project / "bricksmith.toml").write_text(
        '[bundle]\ngenie_spaces = ["genie/sales.py"]\n', encoding="utf-8"
    )
    assert main(base) == 2
    assert (
        main(["bundle", "genie-propose", "stock", "--space-id", "sp1", "--project", str(genie_propose_cli_project)])
        == 4
    )
    capsys.readouterr()


def test_lines_of_the_log_that_cannot_be_read_are_said(
    genie_propose_cli_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run(capsys, genie_propose_cli_project)[1]["unread_lines"] == 0
    with (genie_propose_cli_project / "logs" / "triage.jsonl").open("ab") as log:
        log.write(b'{"space": "sp1"\n\xff\n')
    code, payload = run(capsys, genie_propose_cli_project)
    assert (code, payload["unread_lines"], len(payload["proposals"])) == (0, 2, 2)
    argv = ["bundle", "genie-propose", "sales", "--space-id", "sp1", "--project", str(genie_propose_cli_project)]
    assert main(argv) == 0
    said = capsys.readouterr().out
    assert "2 line(s) of the triage log ([portal.genie] triage_path) could not be read" in said
