"""The Delta queue store's statements over a recording runner: new columns, and a mark guarded by what was read."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.errors import ValidationError
from bricksmith.runner.queue import FAILED, OUTSIDE, PENDING, QUEUE, SUCCEEDED, QueueRow
from bricksmith.runner.queue_delta import COLUMNS, DeltaQueueStore

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

TABLE = "main.ops.task_queue"


class Recording:
    """Answer ``DESCRIBE TABLE`` with ``columns`` and ``SELECT`` with ``rows``; record every statement."""

    def __init__(self, columns: Sequence[str] = (), rows: Sequence[Mapping[str, Any]] = ()) -> None:
        self.columns, self.found = columns, rows
        self.calls: list[tuple[str, dict[str, object]]] = []

    def run(self, statement: str, params: Mapping[str, object] | None = None) -> Sequence[Mapping[str, Any]]:
        self.calls.append((statement, dict(params or {})))
        if statement.startswith("DESCRIBE TABLE"):
            return [{"col_name": name, "data_type": "string"} for name in self.columns]
        if statement.startswith("SELECT"):
            return self.found
        return []


def test_ensure_adds_the_columns_an_older_table_lacks() -> None:
    sql = Recording(columns=[name for name, _ in COLUMNS if name not in {"origin", "opened"}])

    DeltaQueueStore(sql, TABLE).ensure()

    assert sql.calls[-1][0] == f"ALTER TABLE {TABLE} ADD COLUMNS (origin STRING, opened DOUBLE)"


def test_ensure_alters_nothing_on_a_current_table() -> None:
    sql = Recording(columns=[name for name, _ in COLUMNS])

    DeltaQueueStore(sql, TABLE).ensure()

    assert not any(statement.startswith("ALTER") for statement, _ in sql.calls)


def test_a_mark_is_one_update_guarded_by_the_state_and_stamp_read() -> None:
    sql = Recording()
    row = QueueRow("run-1", "main.flow.a", 0, 0.0, (), "fp", state=FAILED, updated=12.5)

    DeltaQueueStore(sql, TABLE).mark(
        row, changes={"state": PENDING, "origin": QUEUE, "claims": 0, "lease_until": 0.0}, now=20.0
    )

    [(statement, params)] = sql.calls
    assert statement.startswith("UPDATE main.ops.task_queue SET ")
    assert "claims = CAST(:set_claims AS INT)" in statement
    assert "lease_until = CAST(:set_lease_until AS DOUBLE)" in statement
    assert "origin = :set_origin" in statement
    assert "state = :set_state" in statement
    assert statement.endswith(
        "WHERE run_id = :run_id AND task_id = :task_id "
        "AND (state = :read_state AND updated = CAST(:read_updated AS DOUBLE))"
    )
    assert params["read_state"] == FAILED
    assert params["read_updated"] == 12.5
    assert params["set_state"] == PENDING
    assert params["now"] == 20.0


def test_a_mark_refuses_a_field_it_may_not_change() -> None:
    sql = Recording()
    row = QueueRow("run-1", "main.flow.a", 0, 0.0, (), "fp")

    with pytest.raises(ValidationError, match="token_x"):
        DeltaQueueStore(sql, TABLE).mark(row, changes={"token_x": ""}, now=1.0)
    assert sql.calls == []


def test_rows_read_the_origin_and_open_time_and_default_them_on_an_older_table() -> None:
    base = {
        "run_id": "run-1", "position": 0, "priority": 0.0, "depends_on": "[]", "plan_fingerprint": "fp",
        "owner": "", "token": "", "lease_until": 0.0, "claims": 0, "result": "", "updated": 1.0,
    }  # fmt: skip
    sql = Recording(
        rows=[
            {**base, "task_id": "main.flow.a", "state": SUCCEEDED, "origin": OUTSIDE, "opened": 7.0},
            {**base, "task_id": "main.flow.b", "state": PENDING},
        ]
    )

    marked, older = DeltaQueueStore(sql, TABLE).rows("run-1")

    assert (marked.origin, marked.opened) == (OUTSIDE, 7.0)
    assert (older.origin, older.opened) == (QUEUE, 0.0)
