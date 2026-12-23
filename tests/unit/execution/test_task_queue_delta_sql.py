"""The Delta queue store's statements over a recording runner: new columns, and a mark guarded by what was read."""

from __future__ import annotations

from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.errors import ValidationError
from bricksmith.monitor.stability.sql import SqlRunner
from bricksmith.runner.queue import FAILED, OUTSIDE, PENDING, QUEUE, SUCCEEDED, SUSPECT, SUSPECT_RECLAIMS, QueueRow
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


def test_a_claim_takes_over_only_a_lost_claim_that_is_no_suspect_and_counts_the_reclaim() -> None:
    sql = Recording()
    row = QueueRow("run-1", "main.flow.a", 0, 0.0, (), "fp")

    DeltaQueueStore(sql, TABLE).claim(row, now=5.0, owner="w1", fence="f1", lease_until=35.0)

    [(statement, params)] = sql.calls
    assert "reclaims = coalesce(reclaims, 0) + CASE WHEN state = 'claimed' THEN 1 ELSE 0 END" in statement
    assert statement.index("reclaims =") < statement.index("state = 'claimed', owner")
    assert "state IN ('pending', 'suspect')" in statement
    assert "AND NOT coalesce(suspect, false) AND coalesce(reclaims, 0) + 1 < CAST(:reclaims AS INT)" in statement
    assert params["reclaims"] == SUSPECT_RECLAIMS


def test_rows_read_reclaims_and_suspect_and_default_them_on_an_older_table() -> None:
    base = {
        "run_id": "run-1", "position": 0, "priority": 0.0, "depends_on": "[]", "plan_fingerprint": "fp",
        "owner": "", "token": "", "lease_until": 0.0, "claims": 2, "result": "", "updated": 1.0,
    }  # fmt: skip
    sql = Recording(
        rows=[
            {**base, "task_id": "main.flow.a", "state": SUSPECT, "reclaims": 2, "suspect": True},
            {**base, "task_id": "main.flow.b", "state": PENDING, "reclaims": None, "suspect": None},
        ]
    )

    suspect, older = DeltaQueueStore(sql, TABLE).rows("run-1")

    assert (suspect.state, suspect.reclaims, suspect.suspect) == (SUSPECT, 2, True)
    assert (older.reclaims, older.suspect) == (0, False)


def test_rows_read_a_warehouse_answer_whose_values_are_all_strings() -> None:
    base = {
        "run_id": "run-1", "position": "1", "priority": "2.5", "depends_on": '["main.flow.a"]',
        "plan_fingerprint": "fp", "owner": "w1", "token": "f1", "lease_until": "35.0", "claims": "1", "result": "",
        "updated": "5.0", "origin": "queue", "opened": "1.0", "reclaims": "0",
    }  # fmt: skip
    sql = Recording(
        rows=[
            {**base, "task_id": "main.flow.b", "state": "claimed", "suspect": "false"},
            {**base, "task_id": "main.flow.c", "state": SUSPECT, "suspect": "true"},
        ]
    )

    claimed, suspect = DeltaQueueStore(sql, TABLE).rows("run-1")

    assert (claimed.position, claimed.priority, claimed.lease_until, claimed.claims) == (1, 2.5, 35.0, 1)
    assert claimed.depends_on == ("main.flow.a",)
    assert claimed.suspect is False
    assert suspect.suspect is True


def test_a_mark_casts_reclaims_and_suspect() -> None:
    sql = Recording()
    row = QueueRow("run-1", "main.flow.a", 0, 0.0, (), "fp", state="claimed", updated=3.0)

    DeltaQueueStore(sql, TABLE).mark(row, changes={"state": SUSPECT, "suspect": True, "reclaims": 2}, now=4.0)

    [(statement, _)] = sql.calls
    assert "reclaims = CAST(:set_reclaims AS INT)" in statement
    assert "suspect = CAST(:set_suspect AS BOOLEAN)" in statement


def test_ensure_adds_the_revision_column_to_an_older_table() -> None:
    sql = Recording(columns=[name for name, _ in COLUMNS if name != "revision"])

    DeltaQueueStore(sql, TABLE).ensure()

    assert sql.calls[-1][0] == f"ALTER TABLE {TABLE} ADD COLUMNS (revision STRING)"


def test_rows_read_the_opening_revision_and_default_a_null_to_unrecorded() -> None:
    base = {
        "run_id": "run-1", "position": 0, "priority": 0.0, "depends_on": "[]", "plan_fingerprint": "fp",
        "owner": "", "token": "", "lease_until": 0.0, "claims": 0, "result": "", "updated": 1.0, "state": PENDING,
    }  # fmt: skip
    sql = Recording(rows=[{**base, "task_id": "main.flow.a", "revision": "v1"}, {**base, "task_id": "main.flow.b"}])

    recorded, older = DeltaQueueStore(sql, TABLE).rows("run-1")

    assert (recorded.revision, older.revision) == ("v1", "")


def test_insert_writes_the_revision_of_each_row() -> None:
    sql = Recording()
    row = QueueRow("run-1", "main.flow.a", 0, 0.0, (), "fp", revision="abc123")

    DeltaQueueStore(sql, TABLE).insert([row])

    [(statement, params)] = sql.calls
    assert "revision: STRING" in statement
    assert '"revision": "abc123"' in str(params["rows"])


class TwoChunks:
    """A warehouse whose finished statement keeps its second row in a second chunk."""

    def __init__(self, columns: Sequence[str], rows: Sequence[Sequence[str | None]]) -> None:
        self.columns, self.rows = columns, rows

    def execute_statement(self, **_: object) -> SimpleNamespace:
        return SimpleNamespace(
            statement_id="s1",
            status=SimpleNamespace(state="SUCCEEDED"),
            manifest=SimpleNamespace(schema=SimpleNamespace(columns=[SimpleNamespace(name=c) for c in self.columns])),
            result=SimpleNamespace(data_array=[self.rows[0]], next_chunk_index=1),
        )

    def get_statement_result_chunk_n(self, statement_id: str, chunk_index: int) -> SimpleNamespace:
        assert statement_id == "s1"
        return SimpleNamespace(data_array=[self.rows[chunk_index]], next_chunk_index=None)

    def runner(self) -> SqlRunner:
        return SqlRunner(SimpleNamespace(statement_execution=self), "wh1", parameter=lambda n, v: (n, v))


def test_a_task_in_the_second_chunk_of_the_result_is_in_the_queue() -> None:
    names = ("run_id", "task_id", "position", "priority", "depends_on", "plan_fingerprint", "state")
    names += ("owner", "token", "lease_until", "claims", "result", "updated")
    rows = [["run-1", f"main.flow.{t}", str(n), "0", "[]", "fp", PENDING, *[None] * 6] for n, t in enumerate("ab")]

    found = DeltaQueueStore(TwoChunks(names, rows).runner(), TABLE).rows("run-1")

    assert [row.task_id for row in found] == ["main.flow.a", "main.flow.b"]
