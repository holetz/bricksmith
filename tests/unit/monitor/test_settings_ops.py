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


def test_rows_filter_with_named_parameters_and_never_run_ddl() -> None:
    sql = FakeSql([{"change_id": "c1"}])
    ops = SettingsOperations(sql, TABLE, now=lambda: NOW)
    assert ops.rows("stability", "orders") == [{"change_id": "c1"}]
    assert ops.rows() == [{"change_id": "c1"}]
    statements = [s for s, _ in sql.calls]
    assert not any(s.startswith("CREATE") for s in statements)
    select, params = sql.calls[0]
    assert "WHERE `monitor` = :monitor AND `entity` = :entity" in select and params == {
        "monitor": "stability", "entity": "orders"}  # fmt: skip
    assert "orders" not in select and "WHERE" not in sql.calls[1][0]


def test_a_missing_table_reads_as_no_rows_and_other_errors_propagate() -> None:
    class Failing(FakeSql):
        def __init__(self, message: str) -> None:
            super().__init__()
            self.message = message

        def run(self, statement: str, params: Any = None) -> list[dict[str, Any]]:  # noqa: ANN401
            super().run(statement, params)
            raise MonitorError(self.message)

    assert SettingsOperations(Failing("[TABLE_OR_VIEW_NOT_FOUND] nope"), TABLE).rows() == []
    with pytest.raises(MonitorError, match="PERMISSION_DENIED"):
        SettingsOperations(Failing("PERMISSION_DENIED"), TABLE).rows()


def test_a_write_creates_the_table_only_when_it_is_missing() -> None:
    class Fresh(FakeSql):
        created = False

        def run(self, statement: str, params: Any = None) -> list[dict[str, Any]]:  # noqa: ANN401
            super().run(statement, params)
            if statement.startswith("CREATE"):
                self.created = True
            elif not self.created:
                msg = "[TABLE_OR_VIEW_NOT_FOUND] main.mon.monitoring_settings"
                raise MonitorError(msg)
            return []

    row = setting_row(
        monitor="model", entity="m", kind="persistence", body={"yellow": 2}, effective_from="2026-03-01",
        state=APPLIED, direction=TIGHTEN, author="ana", reason="x", created_at=NOW,
    )  # fmt: skip
    sql = Fresh()
    ops = SettingsOperations(sql, TABLE, now=lambda: NOW)
    ops.append(row)
    ops.append(row)
    assert [s.split(" ", 1)[0] for s, _ in sql.calls] == ["INSERT", "CREATE", "INSERT", "INSERT"]
    existing = FakeSql()
    SettingsOperations(existing, TABLE).append(row)
    assert [s.split(" ", 1)[0] for s, _ in existing.calls] == ["INSERT"]
