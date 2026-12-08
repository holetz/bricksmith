"""The watcher's state table in Delta: append-only, refused when an existing table is not, transitions round-trip."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.errors import ConfigError
from bricksmith.ops import InputSpec, TableStats, WatchScope, watch_once
from bricksmith.ops.watcher_delta import APPEND_ONLY, DeltaStateStore

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

TABLE = "main.ops.readiness_state"


class FakeSql:
    """Records statements; keeps inserted rows; answers SHOW TBLPROPERTIES with ``append_only``."""

    def __init__(self, append_only: str = "true", *, exists: bool = True) -> None:
        self.append_only, self.exists = append_only, exists
        self.statements: list[str] = []
        self.rows: list[dict[str, object]] = []

    def run(self, statement: str, params: Mapping[str, object] | None = None) -> Sequence[Mapping[str, Any]]:
        self.statements.append(statement)
        if statement.startswith("SHOW TBLPROPERTIES"):
            return [{"key": APPEND_ONLY, "value": self.append_only}]
        if statement.startswith("INSERT"):
            self.rows.append(dict(params or {}))
        if statement.startswith("SELECT"):
            if not self.exists:
                msg = f"[TABLE_OR_VIEW_NOT_FOUND] The table or view {TABLE} cannot be found."
                raise RuntimeError(msg)
            wanted = dict(params or {})
            found = [r for r in self.rows if all(r[k] == v for k, v in wanted.items())]
            found.sort(key=lambda r: (r["at"], r["transition_id"]), reverse="DESC" in statement)  # pyright: ignore[reportArgumentType]
            return found[:1] if "LIMIT 1" in statement else found
        return []


class Inspector:
    def __init__(self, rows: int) -> None:
        self.rows = rows

    def inspect(self, name: str, *, null_columns: Sequence[str] = ()) -> TableStats:  # noqa: ARG002
        return TableStats(name, row_count=self.rows)


def test_ensure_creates_an_append_only_table() -> None:
    sql = FakeSql()

    DeltaStateStore(sql, TABLE).ensure()

    assert sql.statements[0].startswith(f"CREATE TABLE IF NOT EXISTS {TABLE} (`period` STRING")
    assert sql.statements[0].endswith(f"USING delta TBLPROPERTIES ('{APPEND_ONLY}' = 'true')")
    assert sql.statements[1] == f"SHOW TBLPROPERTIES {TABLE} ('{APPEND_ONLY}')"


@pytest.mark.parametrize("value", ["false", "Table main.ops.t does not have property: delta.appendOnly"])
def test_ensure_refuses_an_existing_table_that_is_not_append_only(value: str) -> None:
    sql = FakeSql(value)

    with pytest.raises(ConfigError, match=r"without delta\.appendOnly"):
        DeltaStateStore(sql, TABLE).ensure()
    assert not any(s.startswith(("ALTER", "INSERT")) for s in sql.statements)


def test_transitions_round_trip_through_the_watcher() -> None:
    sql = FakeSql()
    store = DeltaStateStore(sql, TABLE)
    scope = WatchScope("2026-11", "north")
    inputs = [InputSpec("main.src.orders", min_rows=10)]

    watch_once(scope, inputs, Inspector(1), store, now=1.0)
    watch_once(scope, inputs, Inspector(1), store, now=2.0)
    watch_once(scope, inputs, Inspector(50), store, now=3.0)

    history = store.history("2026-11", "north")
    assert [(t.previous, t.state, t.at) for t in history] == [("", "waiting", 1.0), ("waiting", "ready", 3.0)]
    assert store.last(scope) == history[-1]
    assert store.last(WatchScope("2026-11", "south")) is None
    assert len(sql.rows) == 2
    assert all(s.startswith(("CREATE", "SHOW", "INSERT", "SELECT")) for s in sql.statements)
    assert "CAST(:at AS DOUBLE)" in next(s for s in sql.statements if s.startswith("INSERT"))


def test_a_missing_table_holds_no_transitions() -> None:
    store = DeltaStateStore(FakeSql(exists=False), TABLE)

    assert store.last(WatchScope("2026-11")) is None
    assert store.history("2026-11") == []


def test_another_read_error_is_raised() -> None:
    class Broken(FakeSql):
        def run(self, statement: str, params: Mapping[str, object] | None = None) -> Sequence[Mapping[str, Any]]:
            msg = f"PERMISSION_DENIED on {statement} {params}"
            raise RuntimeError(msg)

    with pytest.raises(RuntimeError, match="PERMISSION_DENIED"):
        DeltaStateStore(Broken(), TABLE).history("2026-11")


@pytest.mark.parametrize("name", ["state", "main.ops", "delta.`relative/path`", "main.ops.t; DROP TABLE x"])
def test_a_bad_table_name_is_refused(name: str) -> None:
    with pytest.raises(ConfigError, match="watcher state table"):
        DeltaStateStore(FakeSql(), name)
