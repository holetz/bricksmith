"""The settings table over a fake SQL runner: named parameters only, created once, validated name."""
# ruff: noqa: PT018 - dense assertions

from __future__ import annotations

from typing import Any

import pytest

from bricksmith.monitor.errors import MonitorError
from bricksmith.monitor.settings import APPLIED, SETTINGS_COLUMNS, TIGHTEN, setting_row
from bricksmith.monitor.settings_ops import SettingsOperations, create_statement

TABLE = "main.mon.monitoring_settings"
NOW = "2026-03-01T10:00:00+00:00"


class FakeSql:
    def __init__(self, rows: list[dict[str, Any]] | None = None) -> None:
        self.calls: list[tuple[str, dict[str, object]]] = []
        self.rows = rows or []

    def run(self, statement: str, params: Any = None) -> list[dict[str, Any]]:  # noqa: ANN401
        self.calls.append((statement, dict(params or {})))
        return [] if statement.startswith(("CREATE", "INSERT")) else self.rows


def test_the_table_name_is_validated_and_the_ddl_names_every_column() -> None:
    for bad in ("main.mon", "main.mon.x; DROP TABLE y", "a.b.c.d", ""):
        with pytest.raises(MonitorError, match=r"catalog\.schema\.table_name"):
            SettingsOperations(FakeSql(), bad)
    ddl = create_statement(TABLE)
    assert ddl.startswith(f"CREATE TABLE IF NOT EXISTS {TABLE} (")
    assert all(f"`{c}`" in ddl for c in SETTINGS_COLUMNS) and "`effective_from` DATE" in ddl


def test_rows_create_the_table_once_and_filter_with_named_parameters() -> None:
    sql = FakeSql([{"change_id": "c1"}])
    ops = SettingsOperations(sql, TABLE, now=lambda: NOW)
    assert ops.rows("stability", "orders") == [{"change_id": "c1"}]
    assert ops.rows() == [{"change_id": "c1"}]
    statements = [s for s, _ in sql.calls]
    assert sum(s.startswith("CREATE") for s in statements) == 1
    select, params = sql.calls[1]
    assert "WHERE `monitor` = :monitor AND `entity` = :entity" in select and params == {
        "monitor": "stability", "entity": "orders"}  # fmt: skip
    assert "orders" not in select and "WHERE" not in sql.calls[2][0]


def test_append_writes_every_column_as_a_parameter() -> None:
    sql = FakeSql()
    row = setting_row(
        monitor="stability", entity="o'rders", kind="persistence", body={"yellow": 2}, effective_from="2026-03-01",
        state=APPLIED, direction=TIGHTEN, author="ana", reason="x", created_at=NOW,
    )  # fmt: skip
    assert SettingsOperations(sql, TABLE).append(row) == row
    statement, params = sql.calls[-1]
    assert statement.startswith(f"INSERT INTO {TABLE}") and "CAST(:effective_from AS DATE)" in statement
    assert "o'rders" not in statement and params["entity"] == "o'rders" and set(params) == set(SETTINGS_COLUMNS)
