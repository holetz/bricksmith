"""`bricksmith monitor genie-cost`: Genie spend against budgets from row files."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from bricksmith.cli.main import main
from bricksmith.errors import EXIT_OK, EXIT_USAGE, EXIT_VALIDATION

if TYPE_CHECKING:
    from pathlib import Path

    import pytest


def _rows(path: Path, rows: list[dict]) -> str:
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    return str(path)


def _cost(tmp_path: Path) -> str:
    return _rows(
        tmp_path / "agent_cost.jsonl",
        [
            {"usage_date": "2026-03-01", "space_id": "sales", "list_cost": 12.0, "complete": True},
            {"usage_date": "2026-03-02", "space_id": "sales", "list_cost": 3.0, "complete": False},
        ],
    )


def test_a_breached_budget_alerts_once_and_fails_on_alert(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    budgets = tmp_path / "budgets.json"
    budgets.write_text(json.dumps([{"agent": "sales", "monthly": 10}]), encoding="utf-8")
    messages = _rows(tmp_path / "messages.jsonl", [{"created_date": "2026-03-01", "space_id": "sales"}])
    args = ["monitor", "genie-cost", "--agent-cost", _cost(tmp_path), "--messages", messages, "--month", "2026-03"]
    assert main(["--json", *args, "--budgets", str(budgets)]) == EXIT_OK
    payload = json.loads(capsys.readouterr().out)
    (alert,) = payload["alerts"]
    assert alert["kind"] == "genie_budget"
    assert alert["details"]["spent"] == 15.0
    per_answer = [m for m in payload["measurements"] if m["metric"] == "genie_cost_per_answer"]
    assert per_answer[0]["value"] == 15.0
    assert main([*args, "--budgets", str(budgets), "--fail-on-alert"]) == EXIT_VALIDATION
    assert "ALERT [critical] Genie agent sales" in capsys.readouterr().out


def test_no_budget_means_no_alert(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    args = ["monitor", "genie-cost", "--agent-cost", _cost(tmp_path), "--month", "2026-03", "--fail-on-alert"]
    assert main(args) == EXIT_OK
    assert "sales genie_sql_cost = 15" in capsys.readouterr().out


def test_bad_budgets_and_months_are_usage_errors(tmp_path: Path) -> None:
    budgets = tmp_path / "budgets.json"
    budgets.write_text(json.dumps({"agent": "sales"}), encoding="utf-8")
    cost = _cost(tmp_path)
    assert main(["monitor", "genie-cost", "--agent-cost", cost, "--budgets", str(budgets)]) == EXIT_USAGE
    budgets.write_text(json.dumps([{"agent": "sales", "monthly": 0}]), encoding="utf-8")
    assert main(["monitor", "genie-cost", "--agent-cost", cost, "--budgets", str(budgets)]) == EXIT_USAGE
    budgets.write_text(json.dumps([{"agent": "sales", "weekly": 1}]), encoding="utf-8")
    assert main(["monitor", "genie-cost", "--agent-cost", cost, "--budgets", str(budgets)]) == EXIT_USAGE
    assert main(["monitor", "genie-cost", "--agent-cost", cost, "--month", "03/2026"]) == EXIT_USAGE
