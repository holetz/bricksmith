"""The ``sandbox-sweep`` routine over a fake catalog listing; no workspace."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import TYPE_CHECKING

import pytest

from bricksmith.context import ExecutionContext
from bricksmith.errors import ValidationError
from bricksmith.routines.model import RoutineContext, RoutineResult
from bricksmith.routines.registry import BUILTINS, load_routine
from bricksmith.sandbox import routine as sandbox_routine
from bricksmith.sandbox.routine import sandbox_sweep
from bricksmith.sandbox.sweep import SandboxObject
from bricksmith.sandbox.tag import SandboxTag

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

NOW = datetime(2026, 3, 10, tzinfo=UTC)
OLD = datetime(2026, 1, 1, tzinfo=UTC)
CTX = ExecutionContext(environment="test", bundle_target="dev", naming={"user": "ana"})
TOML = (
    '[sandbox]\ntarget = "dev"\nuntagged_days = 30\n\n[targets.dev]\nschema_prefix = "dev_{user}_"\n\n[targets.prod]\n'
)


@dataclass
class Lister:
    dropped: list[str]

    def objects(self, catalog: str, schema: str) -> Sequence[SandboxObject] | None:
        if f"{catalog}.{schema}" != "main.dev_ana_sales":
            return None
        expired = SandboxTag("ana", "fx", date(2026, 3, 9)).properties()
        return [
            SandboxObject("main.dev_ana_sales.expired", "managed", expired, NOW),
            SandboxObject("main.dev_ana_sales.stale", "view", {}, OLD),
            SandboxObject("main.dev_ana_sales.fresh", "managed", {}, NOW),
        ]

    def drop(self, full_name: str) -> None:
        self.dropped.append(full_name)


def project(root: Path, toml: str = TOML) -> Path:
    (root / "catalogs/main/sales").mkdir(parents=True)
    (root / "bricksmith.toml").write_text(toml, encoding="utf-8")
    return root


def run(root: Path, monkeypatch: pytest.MonkeyPatch, lister: Lister, **options: object) -> RoutineResult:
    monkeypatch.setattr(sandbox_routine, "_lister", lambda _context: lister)
    return sandbox_sweep(RoutineContext(root, CTX, options, lambda: NOW))


def test_the_routine_is_registered_and_loadable() -> None:
    assert BUILTINS["sandbox-sweep"] == "bricksmith.sandbox.routine:sandbox_sweep"
    assert load_routine(BUILTINS["sandbox-sweep"]) is sandbox_sweep


def test_candidates_are_warnings_and_nothing_is_dropped_by_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lister = Lister([])
    result = run(project(tmp_path), monkeypatch, lister)
    assert result.state == "attention"
    assert sorted((f.code, f.subject, f.severity) for f in result.findings) == [
        ("sandbox_expired", "main.dev_ana_sales.expired", "warning"),
        ("sandbox_untagged", "main.dev_ana_sales.stale", "warning"),
    ]
    assert lister.dropped == []


def test_apply_drops_the_candidates_and_reports_info(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    lister = Lister([])
    result = run(project(tmp_path), monkeypatch, lister, apply=True)
    assert result.state == "ok"
    assert {f.severity for f in result.findings} == {"info"}
    assert sorted(lister.dropped) == ["main.dev_ana_sales.expired", "main.dev_ana_sales.stale"]


def test_a_failing_drop_is_reported_and_the_run_is_not_ok(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    class Flaky(Lister):
        def drop(self, full_name: str) -> None:
            if full_name.endswith(".expired"):
                msg = "denied"
                raise RuntimeError(msg)
            super().drop(full_name)

    lister = Flaky([])
    result = run(project(tmp_path), monkeypatch, lister, apply=True)
    assert result.state == "attention"
    assert lister.dropped == ["main.dev_ana_sales.stale"]
    codes = {f.subject: f.code for f in result.findings}
    assert codes == {
        "main.dev_ana_sales.stale": "sandbox_untagged",
        "main.dev_ana_sales.expired": "sandbox_drop_failed",
    }
    assert "1 drop(s) failed" in result.summary


def test_a_project_without_a_sandbox_table_has_nothing_to_sweep(tmp_path: Path) -> None:
    (tmp_path / "bricksmith.toml").write_text('[project]\nname = "p"\n', encoding="utf-8")
    assert sandbox_sweep(RoutineContext(tmp_path, CTX)).state == "ok"


def test_no_execution_context_and_a_refused_scope_are_unknown(tmp_path: Path) -> None:
    project(tmp_path)
    assert sandbox_sweep(RoutineContext(tmp_path)).state == "unknown"
    assert sandbox_sweep(RoutineContext(tmp_path, ExecutionContext("test", bundle_target="dev"))).state == "unknown"


def test_a_non_boolean_apply_is_refused_and_the_lister_needs_a_context(tmp_path: Path) -> None:
    with pytest.raises(ValidationError, match="apply"):
        sandbox_sweep(RoutineContext(tmp_path, CTX, {"apply": 1}))
    with pytest.raises(ValidationError, match="execution context"):
        sandbox_routine._lister(RoutineContext(tmp_path))  # noqa: SLF001
