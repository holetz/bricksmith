"""The ``finops`` routine: its states over row files, an unreadable table and the notifier path."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.costs.routine import finops
from bricksmith.routines.model import RoutineContext
from bricksmith.routines.registry import BUILTINS, load_routine

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

NOW = datetime(2026, 12, 10, 12, tzinfo=UTC)
BASE: dict[str, Any] = {
    "usage_unit": "DBU",
    "currency": "USD",
    "priced": True,
    "sku_name": "JOBS",
    "resource_kind": "job",
}


def row(day: str, attribution: str, cost: float) -> dict[str, Any]:
    return {**BASE, "usage_date": day, "attribution": attribution, "quantity": cost, "list_cost": cost}


def put(root: Path, rows: list[dict[str, Any]], name: str = "rows.jsonl") -> None:
    (root / name).write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")


def context(root: Path, options: Mapping[str, object]) -> RoutineContext:
    return RoutineContext(root, options=options, clock=lambda: NOW)


def test_it_is_registered() -> None:
    assert load_routine(BUILTINS["finops"]) is finops


def test_too_little_history_and_a_new_mover_make_attention_not_ok(tmp_path: Path) -> None:
    put(tmp_path, [row("2026-12-05", "job:a", 95.0), row("2026-12-05", "unattributed", 5.0)])
    result = finops(context(tmp_path, {"rows": "rows.jsonl"}))
    assert result.state == "attention"
    assert [f.code for f in result.findings] == ["FO002", "FO006", "FO006"]  # one mover per attribution


def test_a_failing_rule_fails_the_run_with_critical_findings(tmp_path: Path) -> None:
    put(tmp_path, [row("2026-12-05", "job:a", 80.0), row("2026-12-05", "unattributed", 20.0)])
    result = finops(context(tmp_path, {"rows": "rows.jsonl"}))
    assert result.state == "failed"
    assert result.summary == "1 rule(s) failed: FO001"
    failed = next(f for f in result.findings if f.code == "FO001")
    assert (failed.severity, failed.subject) == ("critical", "unattributed")


DAYS = [f"2026-11-{d:02d}" for d in range(9, 31)] + [f"2026-12-{d:02d}" for d in range(1, 10)]  # 11-09 .. 12-09


def test_a_flat_table_with_history_is_ok(tmp_path: Path) -> None:
    put(tmp_path, [row(d, "job:a", 10.0) for d in DAYS])
    put(tmp_path, [{"usage_date": "2026-12-05", "list_cost": 1.0, "currency": "USD"}], "wasted.jsonl")
    result = finops(context(tmp_path, {"rows": "rows.jsonl", "wasted_rows": "wasted.jsonl"}))
    assert (result.state, result.findings) == ("ok", ())


def test_only_the_top_movers_report_is_attention(tmp_path: Path) -> None:
    # job:b appears this week at 0.5 a day: FO006 lists it, and 0.5 is under min_amount so FO002 stays quiet
    put(tmp_path, [*(row(d, "job:a", 10.0) for d in DAYS), *(row(d, "job:b", 0.5) for d in DAYS[-7:])])
    put(tmp_path, [{"usage_date": "2026-12-05", "list_cost": 1.0, "currency": "USD"}], "wasted.jsonl")
    result = finops(context(tmp_path, {"rows": "rows.jsonl", "wasted_rows": "wasted.jsonl"}))
    assert result.state == "attention"
    assert [(f.code, f.severity, f.subject) for f in result.findings] == [("FO006", "info", "job:b")]


def test_an_unreadable_source_is_unknown(tmp_path: Path) -> None:
    missing = finops(context(tmp_path, {"rows": "absent.jsonl"}))
    assert missing.state == "unknown"
    assert "cannot be read" in missing.summary
    nothing = finops(context(tmp_path, {}))
    assert nothing.state == "unknown"
    assert "needs [costs] table" in nothing.summary


def test_an_empty_table_is_unknown(tmp_path: Path) -> None:
    put(tmp_path, [])
    assert finops(context(tmp_path, {"rows": "rows.jsonl"})).state == "unknown"


def test_a_non_string_option_is_refused_as_unreadable(tmp_path: Path) -> None:
    assert finops(context(tmp_path, {"rows": 3})).state == "unknown"


def test_wasted_rows_feed_the_waste_rule(tmp_path: Path) -> None:
    put(tmp_path, [row("2026-12-05", "job:a", 100.0)])
    put(tmp_path, [{"usage_date": "2026-12-05", "list_cost": 9.0, "currency": "USD"}], "wasted.jsonl")
    result = finops(context(tmp_path, {"rows": "rows.jsonl", "wasted_rows": "wasted.jsonl"}))
    assert result.state == "failed"
    assert [f.code for f in result.findings if f.severity == "critical"] == ["FO003"]


@pytest.mark.parametrize("budget_state", ["over"])
def test_the_budget_fails_the_run_through_the_ops_fallback(tmp_path: Path, budget_state: str) -> None:
    (tmp_path / "bricksmith.toml").write_text("[ops.budgets]\nmax_monthly_cost = 50.0\n", encoding="utf-8")
    put(tmp_path, [row(f"2026-12-{d:02d}", "job:a", 10.0) for d in range(1, 11)])
    result = finops(context(tmp_path, {"rows": "rows.jsonl"}))
    assert result.state == "failed"
    assert any(f.code == "FO004" and f.subject == "project" for f in result.findings)
    assert budget_state == "over"
