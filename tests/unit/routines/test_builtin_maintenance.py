"""The ``maintenance`` routine over a project whose Table tasks declare maintenance; no workspace."""

from __future__ import annotations

import textwrap
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest

from bricksmith.errors import ValidationError
from bricksmith.evolution import routine as maintenance_routine
from bricksmith.evolution.routine import maintenance
from bricksmith.routines.ledger import JsonlLedgerStore, LedgerEntry
from bricksmith.routines.model import RoutineContext
from bricksmith.routines.registry import BUILTINS, load_routine

if TYPE_CHECKING:
    from pathlib import Path

NOW = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
TASK = """
    from bricksmith.tasks import MergeTable

    class Orders(MergeTable):
        keys = ("id",)
        schema = {"id": {"type": "bigint", "nullable": False}}
        maintenance = {"vacuum": {"retain_hours": 200}, "optimize": {}, "schedule": "%s"}

    class Plain(MergeTable):
        keys = ("id",)
        schema = {"id": {"type": "bigint", "nullable": False}}
"""


def project(root: Path, schedule: str = "0 3 * * *") -> Path:
    (root / "bricksmith.toml").write_text('[project]\nname = "p"\n', encoding="utf-8")
    path = root / "catalogs/main/sales/orders.py"
    path.parent.mkdir(parents=True)
    path.write_text(textwrap.dedent(TASK % schedule), encoding="utf-8")
    return root


def context(root: Path, **options: object) -> RoutineContext:
    return RoutineContext(root, options=options, clock=lambda: NOW)


def applied(root: Path, when: datetime) -> None:
    entry = LedgerEntry("maintenance", when.isoformat(), when.isoformat(), "ok", ("maintenance_ran",), "x", "", "")
    JsonlLedgerStore.for_project(root).append(entry)


def test_the_routine_is_registered_and_loadable() -> None:
    assert BUILTINS["maintenance"] == "bricksmith.evolution.routine:maintenance"
    assert load_routine(BUILTINS["maintenance"]) is maintenance


def test_a_due_table_is_a_warning_finding_and_nothing_runs_by_default(tmp_path: Path) -> None:
    result = maintenance(context(project(tmp_path)))
    assert result.state == "attention"
    assert [(f.code, f.severity) for f in result.findings] == [("maintenance_due", "warning")]
    assert "optimize" in result.findings[0].detail
    assert "vacuum" in result.findings[0].detail


def test_a_project_with_no_declared_maintenance_is_ok(tmp_path: Path) -> None:
    (tmp_path / "bricksmith.toml").write_text('[project]\nname = "p"\n', encoding="utf-8")
    assert maintenance(context(tmp_path)).state == "ok"


def test_a_duration_schedule_is_skipped_until_it_elapses_since_the_last_applied_run(tmp_path: Path) -> None:
    project(tmp_path, schedule="7d")
    assert maintenance(context(tmp_path)).state == "attention"
    applied(tmp_path, NOW - timedelta(days=2))
    assert maintenance(context(tmp_path)).state == "ok"
    applied(tmp_path, NOW - timedelta(days=1))
    JsonlLedgerStore.for_project(tmp_path)  # the latest applied run governs
    assert maintenance(context(tmp_path)).state == "ok"


def test_a_duration_schedule_is_due_once_it_has_elapsed(tmp_path: Path) -> None:
    project(tmp_path, schedule="3d")
    applied(tmp_path, NOW - timedelta(days=4))
    assert maintenance(context(tmp_path)).state == "attention"


def test_apply_runs_the_steps_in_order_and_reports_info_findings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ran: list[str] = []

    class Spark:
        def sql(self, statement: str) -> None:
            ran.append(statement)

    monkeypatch.setattr(maintenance_routine, "_spark", lambda _context: Spark())
    result = maintenance(context(project(tmp_path), apply=True))
    assert result.state == "ok"
    assert [f.code for f in result.findings] == ["maintenance_ran"]
    assert [s.split()[0] for s in ran] == ["OPTIMIZE", "VACUUM"]


def test_a_failed_step_is_a_critical_finding_and_fails_the_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    class Spark:
        def sql(self, _statement: str) -> None:
            msg = "boom"
            raise RuntimeError(msg)

    monkeypatch.setattr(maintenance_routine, "_spark", lambda _context: Spark())
    result = maintenance(context(project(tmp_path), apply=True))
    assert result.state == "failed"
    assert [(f.code, f.severity) for f in result.findings] == [("maintenance_failed", "critical")]


def test_apply_without_an_execution_context_is_unknown(tmp_path: Path) -> None:
    result = maintenance(context(project(tmp_path), apply=True))
    assert result.state == "unknown"
    assert "execution context" in result.summary


def test_a_non_boolean_apply_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ValidationError, match="apply"):
        maintenance(context(project(tmp_path), apply="yes"))
