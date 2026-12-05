from __future__ import annotations

import dataclasses

import pytest

from bricksmith.portal.work.models import Progress, SpecSummary, as_str
from bricksmith.portal.work.source import WorkConflictError, WorkError, WorkSource


def test_models_are_frozen() -> None:
    summary = SpecSummary(id="1", title="t")
    with pytest.raises(dataclasses.FrozenInstanceError):
        summary.title = "x"  # type: ignore[misc]
    assert summary.stage is None
    assert summary.stage_derived is False


def test_progress_defaults() -> None:
    assert Progress() == Progress(done=0, total=0, blocked=0, ready=0)


def test_as_str() -> None:
    assert as_str(None) is None
    assert as_str(12) == "12"


def test_conflict_is_a_work_error() -> None:
    err = WorkConflictError("sp-stale", "moved")
    assert isinstance(err, WorkError)
    assert err.code == "sp-stale"
    assert "moved" in str(err)


def test_protocol_is_runtime_checkable() -> None:
    assert not isinstance(object(), WorkSource)
