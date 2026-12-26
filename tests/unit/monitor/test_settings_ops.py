"""The settings table over a fake SQL runner: named parameters only, created once, validated name."""
# ruff: noqa: PT018 - dense assertions

from __future__ import annotations

from typing import Any

import pytest

from bricksmith.monitor import settings_ops
from bricksmith.monitor.errors import MonitorError
from bricksmith.monitor.settings import APPLIED, SETTINGS_COLUMNS, TIGHTEN, setting_row
from bricksmith.monitor.settings_ops import SettingsOperations, create_statement
from tests.fixtures.settings_table import (
    SettingsTable,
    assert_same_answers,
    change,
    drawn_rows,
    told_rows,
)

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

    reads: list[tuple[Any, Any]] = [
        (lambda ops: ops.rows(), []),
        (lambda ops: ops.in_force("model", "m", "2026-01-01").points, []),
        (lambda ops: ops.open_proposals().points, []),
        (lambda ops: ops.newest_of("model", "m", "limits", "psi"), None),
    ]
    for read, nothing in reads:
        assert read(SettingsOperations(Failing("[TABLE_OR_VIEW_NOT_FOUND] nope"), TABLE)) == nothing
        with pytest.raises(MonitorError, match="PERMISSION_DENIED"):
            read(SettingsOperations(Failing("PERMISSION_DENIED"), TABLE))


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


class Cutting(FakeSql):
    """Sorts and cuts as the statement says, over rows held in any order."""

    def run(self, statement: str, params: Any = None) -> list[dict[str, Any]]:  # noqa: ANN401
        super().run(statement, params)
        assert "ORDER BY `created_at` DESC, `change_id` DESC LIMIT " in statement
        newest = sorted(self.rows, key=lambda r: (r["created_at"], r["change_id"]), reverse=True)
        return newest[: int(statement.rsplit(" ", 1)[1])]


def _made(*days: int) -> list[dict[str, Any]]:
    return [{"change_id": f"c{i}", "created_at": f"2026-01-0{day}"} for i, day in enumerate(days)]


@pytest.mark.parametrize(
    ("days", "kept", "since", "partial"),
    [
        ((), [], "", False),
        ((1, 2, 3), ["c0", "c1", "c2"], "", False),
        ((1, 2, 3, 4), ["c1", "c2", "c3"], "2026-01-02", False),
        ((1, 2, 2, 3, 4), ["c3", "c4"], "2026-01-03", False),  # the instant the limit split is left out whole
        ((1, 1, 1, 1), ["c1", "c2", "c3"], "2026-01-01", True),
    ],
)
def test_a_long_table_reads_its_newest_rows_in_order_and_says_the_cut(
    monkeypatch: pytest.MonkeyPatch,
    days: tuple[int, ...],
    kept: list[str],
    since: str,
    partial: bool,  # noqa: FBT001 - a case of the table
) -> None:
    monkeypatch.setattr(settings_ops, "_LIMIT", 3)
    ops = SettingsOperations(Cutting(_made(*days)), TABLE)
    read = ops.read()
    assert [r["change_id"] for r in read.points] == kept
    assert read.cut == ({"since": since, "partial": partial} if since else None)
    assert ops.rows() == read.points


@pytest.mark.parametrize(
    "rows", [told_rows(), *(drawn_rows(seed) for seed in range(12))], ids=lambda rows: f"{len(rows)} rows"
)
def test_what_is_asked_by_what_it_is_equals_the_fold_over_the_same_rows(rows: list[dict[str, Any]]) -> None:
    assert_same_answers(SettingsOperations(SettingsTable(rows), TABLE), rows)


def test_what_is_in_effect_and_what_waits_are_found_below_any_number_of_newer_rows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings_ops, "_LIMIT", 3)
    orders = ("stability", "orders")
    applied, waiting = change(orders, "a", "applied", "2025-01-01"), change(orders, "b", "proposed", "2025-01-02")
    noise = []
    for day in range(1, 9):  # proposed and refused, again and again
        asked = change(orders, "n", "proposed", f"2026-01-0{day}")
        noise += [asked, change(orders, "n", "rejected", f"2026-01-0{day}", of=asked["change_id"])]
    ops = SettingsOperations(SettingsTable([applied, waiting, *noise]), TABLE)
    history = ops.read(*orders)
    assert history.cut and applied not in history.points and waiting not in history.points
    found, proposals = ops.in_force(*orders, "2026-02-01"), ops.open_proposals(*orders)
    assert (found.points, found.cut) == ([applied], None)
    assert (proposals.points, proposals.cut) == ([waiting], None)
    assert ops.newest_of(*orders, "rule", "a") == applied


def test_each_read_keeps_a_bound_and_says_when_it_reached_it(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings_ops, "_LIMIT", 2)
    orders = ("stability", "orders")
    applied = [change(orders, f"k{day}", "applied", f"2026-01-0{day}") for day in (1, 2, 3)]
    proposed = [change(orders, f"p{day}", "proposed", f"2026-02-0{day}") for day in (1, 2, 3)]
    ops = SettingsOperations(SettingsTable(applied + proposed), TABLE)
    found, waiting = ops.in_force(*orders, "2026-03-01"), ops.open_proposals()
    assert found.points == applied[1:] and found.since == applied[1]["created_at"]
    assert waiting.points == proposed[1:] and waiting.since == proposed[1]["created_at"]
    assert ops.open_proposals(change_id=proposed[0]["change_id"]).points == proposed[:1]  # asked by its id: found
    history = ops.read(*orders, limit=1)
    assert history.points == proposed[2:] and history.cut
    assert all(" LIMIT " in statement for statement, _ in ops.sql.calls)  # pyright: ignore[reportAttributeAccessIssue]


def test_the_values_asked_for_are_parameters_and_a_wrong_date_is_refused_before_the_statement() -> None:
    sql = SettingsTable()
    ops = SettingsOperations(sql, TABLE)
    hostile = "x' OR '1'='1"
    ops.in_force(hostile, hostile, "2026-01-01")
    ops.open_proposals(hostile, hostile, change_id=hostile)
    ops.newest_of(hostile, hostile, hostile, hostile)
    assert len(sql.calls) == 3 and all(hostile not in s and hostile in p.values() for s, p in sql.calls)
    with pytest.raises(MonitorError, match="ISO date"):
        ops.in_force("model", "m", "soon")
    assert len(sql.calls) == 3
