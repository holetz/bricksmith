"""Both runs read the settings table: the changes in effect judge, a proposal does not, an unreadable table refuses."""
# ruff: noqa: PT018 - dense assertions on run outcomes

from __future__ import annotations

import textwrap
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.context import ExecutionContext
from bricksmith.graph import load_graph
from bricksmith.monitor.errors import MonitorError
from bricksmith.monitor.model.config import parse_config as parse_model
from bricksmith.monitor.settings import APPLIED, APPROVED, PROPOSED, RELAX, TIGHTEN, apply_model, setting_row
from bricksmith.monitor.stability.config import parse_config as parse_stability
from bricksmith.plan import build_plan
from bricksmith.runner import InMemoryTableIO, apply_plan

if TYPE_CHECKING:
    from pathlib import Path

    from bricksmith.runner import RunReport

SETTINGS = "main.ops.monitoring_settings"
DATASET = "main.sales.orders"  # the entity of a stability run is the dataset it names
PAST = "2020-01-01T00:00:00+00:00"
STRICT = {
    "id": "amount-psi",
    "metric": "psi",
    "column": "amount",
    "limits": {"green": 0.1, "red": 0.2, "direction": "both", "center": 1.0},
}  # a PSI near 0 is red


def _row(monitor: str, entity: str, kind: str, key: str, body: object, *, state: str = APPLIED) -> dict[str, Any]:  # noqa: PLR0913
    return setting_row(
        monitor=monitor, entity=entity, kind=kind, key=key, body=body, effective_from="2020-01-01", state=state,
        direction=TIGHTEN if state == APPLIED else RELAX, author="ana", reason="r", created_at=PAST,
    )  # fmt: skip


def test_the_settings_key_is_declared_on_both_monitors_and_serialized_only_when_set() -> None:
    stability = parse_stability({"period": "month", "settings": {"table": SETTINGS}})
    assert stability.settings_table == SETTINGS and stability.to_dict()["settings"] == {"table": SETTINGS}
    assert "settings" not in parse_stability({"period": "month"}).to_dict()
    model = {"model": "m", "period": "month", "score": "s", "references": {"development": {"sample": "d"}},
             "sample": "x"}  # fmt: skip
    assert parse_model({**model, "settings": {"table": SETTINGS}}).to_dict()["settings"] == {"table": SETTINGS}
    assert "settings" not in parse_model(model).to_dict()
    for bad in ({"table": "nope"}, "main.ops.t", {"table": SETTINGS, "x": 1}):
        with pytest.raises(MonitorError, match="settings must be exactly"):
            parse_stability({"period": "month", "settings": bad})
        with pytest.raises(MonitorError, match="settings must be exactly"):
            parse_model({**model, "settings": bad})


def test_the_model_settings_keep_the_declared_limits_of_other_metrics() -> None:
    config = parse_model({
        "model": "m", "period": "month", "score": "s", "references": {"development": {"sample": "d"}}, "sample": "x",
        "limits": {"csi": {"green": 0.05, "red": 0.1}},
    })  # fmt: skip
    applied = apply_model(config, [_row("model", "m", "limits", "psi", {"green": 0.01, "red": 0.02})], "2026-01-01")
    assert applied.limits["psi"] is not None and applied.limits["psi"].red == 0.02
    assert applied.limits["csi"] == config.limits["csi"]


def _stability_project(root: Path) -> Path:
    path = root / "catalogs/main/sales/orders.py"
    path.parent.mkdir(parents=True)
    path.write_text(
        textwrap.dedent(
            f"""
            from bricksmith.tasks import StabilityMonitor

            class Orders(StabilityMonitor):
                stability_period = "month"
                stability_min_rows = 10
                stability_psi_limits = "fixed"
                stability_min_rows_per_bin = 0
                stability_baseline = "previous"
                stability_settings = {{"table": "{SETTINGS}"}}

                def run(self, ctx):
                    rows = []
                    for m in range(1, 4):
                        rows += [{{"month": f"2026-{{m:02d}}", "amount": float(i % 20) + i * 0.013}} for i in range(80)]
                    ctx.write("orders", rows)
            """
        ),
        encoding="utf-8",
    )
    return root


def _run(root: Path, io: InMemoryTableIO) -> RunReport:
    execution = ExecutionContext(environment="test")
    graph = load_graph(root, context=execution)
    return apply_plan(build_plan(graph), graph, project_root=root, execution=execution, table_io=io)


class _SettingsFailsIO(InMemoryTableIO):
    """A table I/O whose read of the settings table fails with ``message`` (a Spark error text)."""

    def __init__(self, message: str) -> None:
        super().__init__()
        self.message = message

    def read(self, physical: str) -> object:
        if physical == SETTINGS:
            raise RuntimeError(self.message)
        return super().read(physical)


NOT_FOUND = f"[TABLE_OR_VIEW_NOT_FOUND] The table or view `{SETTINGS}` cannot be found."
DENIED = f"[INSUFFICIENT_PERMISSIONS] User does not have SELECT on table {SETTINGS}."


def _ruled(io: InMemoryTableIO, table: str, rule: str) -> list[dict[str, Any]]:
    rows = io.tables[table]
    assert isinstance(rows, list)
    return [r for r in rows if r.get("rule_id") == rule]


def test_a_stability_run_judges_with_the_rule_in_effect_and_not_with_a_proposal(tmp_path: Path) -> None:
    root = _stability_project(tmp_path / "a")
    io = InMemoryTableIO({SETTINGS: [_row("stability", DATASET, "rule", "amount-psi", STRICT)]})
    _run(root, io)
    ruled = _ruled(io, "main.sales.stability_results", "amount-psi")
    assert ruled and {r["status"] for r in ruled if r["status"] in ("green", "yellow", "red")} == {"red"}

    root = _stability_project(tmp_path / "b")
    proposal = _row("stability", DATASET, "rule", "amount-psi", STRICT, state=PROPOSED)
    io = InMemoryTableIO({SETTINGS: [proposal]})
    assert _run(root, io).ok
    assert _ruled(io, "main.sales.stability_results", "amount-psi") == []

    root = _stability_project(tmp_path / "c")
    approved = setting_row(
        monitor="stability", entity=DATASET, kind="rule", key="amount-psi", body=STRICT, effective_from="2020-01-01",
        state=APPROVED, direction=RELAX, author="bo", reason="ok", created_at=PAST, refers_to=proposal["change_id"],
    )  # fmt: skip
    io = InMemoryTableIO({SETTINGS: [proposal, approved]})
    _run(root, io)
    assert _ruled(io, "main.sales.stability_results", "amount-psi")


def test_an_unreadable_settings_table_refuses_the_stability_check(tmp_path: Path) -> None:
    io = _SettingsFailsIO(DENIED)
    report = _run(_stability_project(tmp_path), io)
    text = repr(report)
    assert f"table {SETTINGS} cannot be read" in text
    assert "main.sales.stability_results" not in io.tables


def test_a_missing_settings_table_reads_as_no_rows_in_the_stability_check(tmp_path: Path) -> None:
    io = _SettingsFailsIO(NOT_FOUND)
    report = _run(_stability_project(tmp_path), io)
    assert "cannot be read" not in repr(report)
    assert "main.sales.stability_results" in io.tables


MODEL_TASK = """
from bricksmith.tasks import ModelMonitor

MONTHS = [("dev", "2025-01"), ("dev", "2025-02"), ("prod", "2025-03"), ("prod", "2025-04")]


class Scores(ModelMonitor):
    outputs = "scores"
    monitoring_model = "churn"
    monitoring_period = "month"
    monitoring_score = "score"
    monitoring_sample = "sample"
    monitoring_references = {"development": {"sample": "dev"}}
    monitoring_min_rows = 10
    monitoring_metrics = ["score_psi"]
    monitoring_settings = {"table": "SETTINGS"}

    def run(self, ctx):
        rows = []
        for sample, month in MONTHS:
            shift = 0.05 if sample == "prod" else 0.0
            rows += [{"month": month, "sample": sample, "score": min((i * 37 % 100) / 100 + shift, 0.99)}
                     for i in range(100)]
        ctx.write("scores", rows)
"""


def _model_project(root: Path) -> Path:
    path = root / "catalogs/main/risk/scores.py"
    path.parent.mkdir(parents=True)
    path.write_text(textwrap.dedent(MODEL_TASK).replace("SETTINGS", SETTINGS), encoding="utf-8")
    return root


def _psi_lights(io: InMemoryTableIO) -> set[str]:
    rows = io.tables["main.risk.model_monitoring_results"]
    assert isinstance(rows, list)
    return {r["light"] for r in rows if r["metric"] == "psi" and r["monitoring_period"] >= "2025-03"}


def test_a_model_run_judges_with_the_limits_in_effect_and_not_with_a_proposal(tmp_path: Path) -> None:
    io = InMemoryTableIO({SETTINGS: []})
    _run(_model_project(tmp_path / "a"), io)
    assert _psi_lights(io) == {"green"}

    io = InMemoryTableIO({SETTINGS: [_row("model", "churn", "limits", "psi", {"green": 0.0, "red": 0.0})]})
    _run(_model_project(tmp_path / "b"), io)
    assert _psi_lights(io) == {"red"}

    proposed = _row("model", "churn", "limits", "psi", {"green": 0.0, "red": 0.0}, state=PROPOSED)
    io = InMemoryTableIO({SETTINGS: [proposed]})
    _run(_model_project(tmp_path / "c"), io)
    assert _psi_lights(io) == {"green"}


def test_an_unreadable_settings_table_refuses_the_model_check(tmp_path: Path) -> None:
    io = _SettingsFailsIO(DENIED)
    report = _run(_model_project(tmp_path), io)
    assert f"table {SETTINGS} cannot be read" in repr(report)


def test_a_missing_settings_table_reads_as_no_rows_in_the_model_check(tmp_path: Path) -> None:
    io = _SettingsFailsIO(NOT_FOUND)
    report = _run(_model_project(tmp_path), io)
    assert "cannot be read" not in repr(report)
    assert "main.risk.model_monitoring_results" in io.tables
