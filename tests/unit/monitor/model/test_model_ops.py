"""Model monitoring workspace operations over a fake SQL runner, and the protocol both monitors satisfy."""
# ruff: noqa: PT018 - dense assertions

from __future__ import annotations

from typing import Any

from bricksmith.monitor.operations import Operations as OperationsProtocol
from bricksmith.monitor.stability.ops import Operations as StabilityOperations

NOW = "2026-02-01T10:00:00+00:00"


class FakeSql:
    def __init__(self, rows: list[dict[str, Any]] | None = None) -> None:
        self.calls: list[tuple[str, dict[str, object]]] = []
        self.rows = rows or []

    def run(self, statement: str, params: Any = None) -> list[dict[str, Any]]:  # noqa: ANN401
        self.calls.append((statement, dict(params or {})))
        return self.rows


def test_stability_operations_satisfy_the_shared_protocol() -> None:
    ops: OperationsProtocol = StabilityOperations(FakeSql(), "main.mon", now=lambda: NOW)
    assert isinstance(ops, OperationsProtocol)


def test_stability_decide_writes_the_act_row() -> None:
    sql = FakeSql()
    ops = StabilityOperations(sql, "main.mon", now=lambda: NOW)
    row = ops.decide("orders", alert_id="a1", action="analysis", reason="looking", author="ana")
    assert row["alert_id"] == "a1" and row["author"] == "ana"
    assert sql.calls and sql.calls[0][1]["alert_id"] == "a1"
