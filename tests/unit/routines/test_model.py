"""The routine contract: states, severities, round trips and the built-in doctor routine."""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING

import pytest

from bricksmith.errors import ValidationError
from bricksmith.routines.model import RoutineContext, RoutineFinding, RoutineResult
from bricksmith.routines.registry import BUILTINS, doctor, load_routine

if TYPE_CHECKING:
    from pathlib import Path


def test_result_round_trips_through_from_dict() -> None:
    result = RoutineResult("attention", (RoutineFinding("X001", "info", "a", "detail"),), ("out.md",), "one finding")
    assert RoutineResult.from_dict(result.to_dict()) == result
    assert list(result.to_dict()) == sorted(result.to_dict())


def test_state_and_severity_are_validated() -> None:
    with pytest.raises(ValidationError, match="state"):
        RoutineResult("passed")
    with pytest.raises(ValidationError, match="severity"):
        RoutineFinding("X001", "fatal", "a", "b")


def test_context_defaults_to_a_utc_clock(tmp_path: Path) -> None:
    context = RoutineContext(tmp_path)
    assert context.clock().utcoffset() == timedelta(0)
    assert context.execution is None
    assert dict(context.options) == {}


def test_load_routine_refuses_a_missing_implementation() -> None:
    with pytest.raises(ValidationError, match="cannot be loaded"):
        load_routine("bricksmith.routines.registry:nope")
    with pytest.raises(ValidationError, match="cannot be loaded"):
        load_routine("no_such_module_here:run")
    assert load_routine(BUILTINS["doctor"]) is doctor


def test_doctor_routine_turns_a_failed_check_into_a_finding(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from bricksmith import doctor as doctor_module  # noqa: PLC0415

    failing = doctor_module.DoctorReport(
        (doctor_module.Finding("DR001", "python version", "failed", "old", "upgrade"),)
    )
    monkeypatch.setattr(doctor_module, "run_doctor", lambda _root: failing)
    result = doctor(RoutineContext(tmp_path))
    assert result.state == "failed"
    assert [f.code for f in result.findings] == ["DR001"]
    assert "upgrade" in result.findings[0].detail


def test_doctor_routine_is_ok_when_nothing_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from bricksmith import doctor as doctor_module  # noqa: PLC0415

    monkeypatch.setattr(doctor_module, "run_doctor", lambda _root: doctor_module.DoctorReport(()))
    assert doctor(RoutineContext(tmp_path)).state == "ok"
