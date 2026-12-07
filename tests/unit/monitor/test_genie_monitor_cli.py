"""`bricksmith monitor genie`: Genie quality alerts from row files, declared rules and agents to re-benchmark."""

from __future__ import annotations

import json
import textwrap
from typing import TYPE_CHECKING

from bricksmith.cli.main import main
from bricksmith.errors import EXIT_OK, EXIT_VALIDATION

if TYPE_CHECKING:
    from pathlib import Path

    import pytest


def _rows(path: Path, rows: list[dict]) -> str:
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    return str(path)


def _benchmarks(tmp_path: Path) -> str:
    rows = []
    for run, at, revision, verdicts in (
        ("r1", "2026-12-01T00:00:00+00:00", "a1", {"q1": "pass", "q2": "pass"}),
        ("r2", "2026-12-02T00:00:00+00:00", "b2", {"q1": "pass", "q2": "fail"}),
    ):
        rows += [
            {
                "space": "sales",
                "run_id": run,
                "run_at": at,
                "question": q,
                "verdict": v,
                "revision": revision,
                "target": "prod",
                "regression": run == "r2" and v == "fail",
            }
            for q, v in verdicts.items()
        ]
    return _rows(tmp_path / "benchmarks.jsonl", rows)


def test_drop_alert_names_agent_and_revision_and_fails_on_alert(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rules = tmp_path / "rules.json"
    rules.write_text(json.dumps([{"name": "drop", "metric": "genie_pass_rate_drop", "op": ">", "threshold": 0.2}]))
    args = ["monitor", "genie", "--benchmarks", _benchmarks(tmp_path), "--rules", str(rules)]
    assert main(["--json", *args]) == EXIT_OK
    payload = json.loads(capsys.readouterr().out)
    (alert,) = payload["alerts"]
    assert alert["details"]["agent"] == "sales"
    assert alert["details"]["revision"] == "b2"
    assert main([*args, "--fail-on-alert"]) == EXIT_VALIDATION
    assert "ALERT [warning] Genie agent sales revision b2" in capsys.readouterr().out


def test_default_rules_and_message_rows(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rows = [
        {
            "space_id": "s1",
            "created_at": f"2026-12-01T10:{i:02d}:00",
            "failed": i < 6,
            "rating": "none",
            "has_sql": True,
        }
        for i in range(12)
    ]
    messages = _rows(tmp_path / "messages.jsonl", rows)
    assert main(["--json", "monitor", "genie", "--messages", messages, "--window-start", "2026-12-01"]) == EXIT_OK
    payload = json.loads(capsys.readouterr().out)
    assert [alert["details"]["metric"] for alert in payload["alerts"]] == ["genie_failure_rate"]


def test_changed_table_lists_agents_to_rebenchmark(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    project = tmp_path / "project"
    (project / "spaces").mkdir(parents=True)
    (project / "bricksmith.toml").write_text('[bundle]\ngenie_spaces = ["spaces/agents.py"]\n', encoding="utf-8")
    (project / "spaces" / "agents.py").write_text(
        textwrap.dedent("""
            from bricksmith.dab.genie import GenieSpaceSpec, TableSource

            SALES = GenieSpaceSpec("sales", "Sales", "w", sources=(TableSource(task="main.shop.orders"),))
        """),
        encoding="utf-8",
    )
    base = ["monitor", "genie", "--benchmarks", _benchmarks(tmp_path), "--project", str(project)]
    assert main(["--json", *base, "--changed-table", "main.shop.orders"]) == EXIT_OK
    assert json.loads(capsys.readouterr().out)["rebenchmark"] == ["sales"]
    assert main([*base, "--changed-table", "main.shop.other"]) == EXIT_OK
    assert "rebenchmark: none" in capsys.readouterr().out


def test_usage_errors(tmp_path: Path) -> None:
    assert main(["monitor", "genie"]) == 2
    assert main(["monitor", "genie", "--benchmarks", _benchmarks(tmp_path), "--changed-table", "t"]) == 2
    bad = tmp_path / "rules.json"
    bad.write_text(json.dumps([{"name": "x"}]))
    assert main(["monitor", "genie", "--benchmarks", _benchmarks(tmp_path), "--rules", str(bad)]) == 2
