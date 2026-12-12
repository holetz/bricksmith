"""The ``governance-drift`` routine over the packaged example and fake live state; no workspace."""

from __future__ import annotations

import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from bricksmith.context import ExecutionContext
from bricksmith.errors import ValidationError
from bricksmith.governance import routine as governance_routine
from bricksmith.governance.model import LiveResource
from bricksmith.governance.routine import governance_drift
from bricksmith.routines.model import RoutineContext, RoutineResult
from bricksmith.routines.registry import BUILTINS, load_routine

if TYPE_CHECKING:
    from collections.abc import Mapping

    from bricksmith.governance.model import DesiredState

EXAMPLE = Path(__file__).resolve().parents[3] / "examples" / "governance" / "governance.toml"
NOW = datetime(2026, 12, 10, tzinfo=UTC)
OPTIONS = {"tasks": False, "variables": {"schema": "s"}}


def run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, live: Mapping[str, LiveResource]) -> RoutineResult:
    shutil.copy(EXAMPLE, tmp_path / "governance.toml")
    monkeypatch.setattr(governance_routine, "_live", lambda _context, _desired: live)
    context = RoutineContext(tmp_path, ExecutionContext("free", catalog="c"), OPTIONS, lambda: NOW)
    return governance_drift(context)


def test_the_routine_is_registered_and_loadable() -> None:
    assert BUILTINS["governance-drift"] == "bricksmith.governance.routine:governance_drift"
    assert load_routine(BUILTINS["governance-drift"]) is governance_drift


def test_missing_controls_are_drift_findings_with_the_rule_as_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = run(tmp_path, monkeypatch, {"c.s.orders": LiveResource(exists=True)})
    assert result.state == "failed"
    codes = {f.code for f in result.findings}
    assert "governance.drift.missing" in codes
    assert all(f.subject for f in result.findings)
    assert {f.severity for f in result.findings} <= {"critical", "warning", "info"}


def test_a_resource_the_platform_does_not_have_is_reported_not_raised(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = run(tmp_path, monkeypatch, {"c.s.orders": LiveResource(exists=False)})
    assert result.state in {"failed", "attention"}
    assert result.findings


def test_no_execution_context_is_unknown(tmp_path: Path) -> None:
    result = governance_drift(RoutineContext(tmp_path, options=OPTIONS))
    assert result.state == "unknown"
    assert "execution context" in result.summary


def test_an_unreadable_declaration_is_unknown_not_a_crash(tmp_path: Path) -> None:
    context = RoutineContext(tmp_path, ExecutionContext("free"), OPTIONS)
    result = governance_drift(context)
    assert result.state == "unknown"
    assert "cannot run" in result.summary


def test_bad_options_are_refused(tmp_path: Path) -> None:
    with pytest.raises(ValidationError, match="variables"):
        governance_drift(RoutineContext(tmp_path, ExecutionContext("free"), {"variables": {"a": 1}}))


def test_the_live_read_needs_an_execution_context(tmp_path: Path) -> None:
    desired: DesiredState = None  # type: ignore[assignment]
    with pytest.raises(ValidationError, match="execution context"):
        governance_routine._live(RoutineContext(tmp_path), desired)  # noqa: SLF001
