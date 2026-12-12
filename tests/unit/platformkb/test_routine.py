"""The ``platform-impact`` routine over a synthetic store."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest

from bricksmith.errors import ValidationError
from bricksmith.platformkb.model import Record
from bricksmith.platformkb.routine import platform_impact
from bricksmith.platformkb.store import Store
from bricksmith.platformkb.triage import Triage, TriageEntry
from bricksmith.routines.model import RoutineContext
from bricksmith.routines.registry import BUILTINS, load_routine

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

NOW = datetime(2026, 12, 9, tzinfo=UTC)


def context(root: Path, options: Mapping[str, int] | None = None) -> RoutineContext:
    return RoutineContext(root, options=options or {}, clock=lambda: NOW)


def put(root: Path, title: str, published: str = "2026-12-08") -> None:
    Store(root / "platform").append(
        [
            Record(
                "r" + published,
                "notes",
                title,
                "https://example.org/r",
                published,
                (),
                "unspecified",
                None,
                "",
                published,
            )
        ]
    )


def test_it_is_registered() -> None:
    assert load_routine(BUILTINS["platform-impact"]) is platform_impact


def test_missing_store_is_unknown(tmp_path: Path) -> None:
    assert platform_impact(context(tmp_path)).state == "unknown"


def test_stale_store_is_unknown(tmp_path: Path) -> None:
    put(tmp_path, "system.billing.attributed_cost will be removed", "2026-10-01")
    assert platform_impact(context(tmp_path)).state == "unknown"


def test_untriaged_high_fails_and_triage_clears_it(tmp_path: Path) -> None:
    put(tmp_path, "system.billing.attributed_cost will be removed")
    result = platform_impact(context(tmp_path))
    assert (result.state, [f.code for f in result.findings], result.findings[0].severity) == (
        "failed",
        ["PK001"],
        "critical",
    )
    Triage(tmp_path / "platform").append(
        [TriageEntry("r2026-12-08", "system.billing.attributed_cost", "ack", "ok", "2026-12-09")]
    )
    assert platform_impact(context(tmp_path)).state == "ok"


def test_lower_findings_are_attention(tmp_path: Path) -> None:
    put(tmp_path, "Attributed cost system table tip")
    result = platform_impact(context(tmp_path))
    assert (result.state, [f.severity for f in result.findings]) == ("attention", ["info"])


def test_nothing_relevant_is_ok(tmp_path: Path) -> None:
    put(tmp_path, "Something unrelated")
    assert platform_impact(context(tmp_path)).state == "ok"


def test_window_bounds_the_records(tmp_path: Path) -> None:
    put(tmp_path, "system.billing.attributed_cost will be removed", "2026-11-01")
    put(tmp_path, "Something unrelated")
    assert platform_impact(context(tmp_path, {"window_days": 7})).state == "ok"
    assert platform_impact(context(tmp_path, {"window_days": 60})).state == "failed"


@pytest.mark.parametrize("options", [{"window_days": 0}, {"stale_days": True}])
def test_bad_options_are_refused(tmp_path: Path, options: Mapping[str, int]) -> None:
    with pytest.raises(ValidationError):
        platform_impact(context(tmp_path, options))
