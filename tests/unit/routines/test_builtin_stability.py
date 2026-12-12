"""The ``stability`` routine over fake status rows; no workspace."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.errors import ValidationError
from bricksmith.monitor.errors import MonitorError
from bricksmith.monitor.stability import routine as stability_routine
from bricksmith.monitor.stability.routine import stability
from bricksmith.routines.model import RoutineContext, RoutineResult
from bricksmith.routines.registry import BUILTINS, load_routine

if TYPE_CHECKING:
    from pathlib import Path

OPTIONS = {"warehouse": "w1", "scope": "main.monitor"}


def row(dataset: str, status: str = "green", run: str = "passed") -> dict[str, Any]:
    return {"dataset": dataset, "status": status, "last_run_status": run, "latest_period": "2026-12"}


def run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, rows: list[dict[str, Any]], **options: object
) -> RoutineResult:
    monkeypatch.setattr(stability_routine, "_status_rows", lambda *_args: rows)
    context = RoutineContext(tmp_path, options={**OPTIONS, **options}, clock=lambda: datetime(2026, 12, 10, tzinfo=UTC))
    return stability(context)


def test_the_routine_is_registered_and_loadable() -> None:
    assert BUILTINS["stability"] == "bricksmith.monitor.stability.routine:stability"
    assert load_routine(BUILTINS["stability"]) is stability


def test_green_datasets_are_ok(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    result = run(tmp_path, monkeypatch, [row("a"), row("b")])
    assert (result.state, result.findings) == ("ok", ())


def test_a_failed_gate_fails_the_run_and_a_red_period_needs_attention(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    failed = run(tmp_path, monkeypatch, [row("a", "red", "failed"), row("b", "red")])
    assert failed.state == "failed"
    assert [(f.code, f.subject, f.severity) for f in failed.findings] == [
        ("stability_gate_failed", "a", "critical"),
        ("stability_red", "b", "warning"),
    ]
    assert run(tmp_path, monkeypatch, [row("b", "red")]).state == "attention"
    assert run(tmp_path, monkeypatch, [row("c", "yellow")]).findings[0].code == "stability_yellow"
    assert run(tmp_path, monkeypatch, [row("d", "green", "error")]).findings[0].code == "stability_run_error"


def test_no_dataset_and_missing_options_are_unknown(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert run(tmp_path, monkeypatch, []).state == "unknown"
    context = RoutineContext(tmp_path, options={})
    assert stability(context).state == "unknown"


def test_an_unreadable_table_is_unknown_not_a_crash(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*_args: object) -> list[dict[str, Any]]:
        msg = "no table"
        raise MonitorError(msg)

    monkeypatch.setattr(stability_routine, "_status_rows", boom)
    result = stability(RoutineContext(tmp_path, options=OPTIONS))
    assert result.state == "unknown"
    assert "no table" in result.summary


def test_a_non_string_option_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(ValidationError, match="warehouse"):
        run(tmp_path, monkeypatch, [], warehouse=3)
