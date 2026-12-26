"""The Statement Execution wrapper and the named-parameter writes."""
# ruff: noqa: PT018 - dense assertions

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from bricksmith.monitor.errors import MonitorError
from bricksmith.monitor.stability.sql import SqlRunner, write_row


def _response(state: str, data: list[list[str]] | None = None, *, message: str = "") -> SimpleNamespace:
    columns = [SimpleNamespace(name="dataset"), SimpleNamespace(name="period")]
    return SimpleNamespace(
        statement_id="s1",
        status=SimpleNamespace(state=state, error=SimpleNamespace(message=message) if message else None),
        result=SimpleNamespace(data_array=data),
        manifest=SimpleNamespace(schema=SimpleNamespace(columns=columns)),
    )


class _Api:
    def __init__(self, *responses: SimpleNamespace) -> None:
        self.responses = list(responses)
        self.calls: list[dict[str, Any]] = []
        self.polled = 0
        self.cancelled: list[str] = []

    def cancel_execution(self, statement_id: str) -> None:
        self.cancelled.append(statement_id)

    def execute_statement(self, **kwargs: Any) -> SimpleNamespace:  # noqa: ANN401
        self.calls.append(kwargs)
        return self.responses.pop(0)

    def get_statement(self, _: str) -> SimpleNamespace:
        self.polled += 1
        return self.responses.pop(0)


def _runner(api: _Api) -> SqlRunner:
    return SqlRunner(SimpleNamespace(statement_execution=api), "wh1", parameter=lambda n, v: (n, v), poll_seconds=0)


def test_rows_come_back_as_dictionaries_and_values_travel_as_parameters() -> None:
    api = _Api(_response("SUCCEEDED", [["orders", "2025-04"]]))
    rows = _runner(api).run("SELECT * FROM t WHERE dataset = :dataset", {"dataset": "o'; DROP TABLE x"})
    assert rows == [{"dataset": "orders", "period": "2025-04"}]
    call = api.calls[0]
    assert call["warehouse_id"] == "wh1" and call["parameters"] == [("dataset", "o'; DROP TABLE x")]
    assert "DROP" not in call["statement"]


def test_a_running_statement_is_polled_and_a_failure_is_reported() -> None:
    api = _Api(_response("RUNNING"), _response("SUCCEEDED", []))
    assert _runner(api).run("SELECT 1") == [] and api.polled == 1
    with pytest.raises(MonitorError, match="failed: boom"):
        _runner(_Api(_response("FAILED", message="boom"))).run("SELECT 1")
    with pytest.raises(MonitorError, match="did not finish"):
        SqlRunner(
            SimpleNamespace(statement_execution=_Api(_response("RUNNING"), _response("RUNNING"))),
            "wh1", parameter=lambda n, v: (n, v), poll_seconds=0, max_polls=1,
        ).run("SELECT 1")  # fmt: skip


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        self.now += 40.0
        return self.now


def test_a_statement_past_the_timeout_is_cancelled_and_reported() -> None:
    api = _Api(*[_response("RUNNING") for _ in range(5)])
    runner = SqlRunner(
        SimpleNamespace(statement_execution=api), "wh1", parameter=lambda n, v: (n, v),
        poll_seconds=0, timeout_seconds=100, clock=_Clock(),
    )  # fmt: skip
    with pytest.raises(MonitorError, match=r"s1 timed out after 100 s and was cancelled"):
        runner.run("SELECT 1")
    assert api.cancelled == ["s1"] and api.polled == 2
    assert api.calls[0]["wait_timeout"] == "30s"


def test_the_first_wait_follows_a_short_timeout_and_a_failed_cancel_still_reports_the_timeout() -> None:
    class Broken(_Api):
        def cancel_execution(self, statement_id: str) -> None:
            raise RuntimeError(statement_id)

    api = Broken(_response("RUNNING"))
    runner = SqlRunner(
        SimpleNamespace(statement_execution=api), "wh1", parameter=lambda n, v: (n, v),
        timeout_seconds=1, clock=_Clock(),
    )  # fmt: skip
    with pytest.raises(MonitorError, match="timed out after 1 s"):
        runner.run("SELECT 1")
    assert api.calls[0]["wait_timeout"] == "5s"


def test_a_statement_that_finishes_inside_the_timeout_returns_its_rows() -> None:
    api = _Api(_response("SUCCEEDED", [["orders", "2025-04"]]))
    runner = SqlRunner(
        SimpleNamespace(statement_execution=api), "wh1", parameter=lambda n, v: (n, v), timeout_seconds=120
    )
    assert runner.run("SELECT 1") == [{"dataset": "orders", "period": "2025-04"}] and not api.cancelled


class _Chunks(_Api):
    """A finished statement whose result is ``chunks``; the chunk numbered ``broken`` cannot be read."""

    def __init__(self, *chunks: list[list[str]], broken: int | None = None, **manifest: Any) -> None:  # noqa: ANN401
        self.chunks, self.broken = chunks, broken
        self.asked: list[tuple[str, int]] = []
        first = _response("SUCCEEDED")
        first.result = self._chunk(0)
        counts = {"truncated": False, "total_chunk_count": len(chunks), "total_row_count": sum(map(len, chunks))}
        first.manifest = SimpleNamespace(schema=first.manifest.schema, **{**counts, **manifest})
        super().__init__(first)

    def _chunk(self, index: int) -> SimpleNamespace:
        following = index + 1 if index + 1 < len(self.chunks) else None
        return SimpleNamespace(data_array=self.chunks[index], next_chunk_index=following)

    def get_statement_result_chunk_n(self, statement_id: str, chunk_index: int) -> SimpleNamespace:
        self.asked.append((statement_id, chunk_index))
        if chunk_index == self.broken:
            msg = "statement s1 was not found or does not exist"
            raise LookupError(msg)
        return self._chunk(chunk_index)


def test_every_chunk_of_a_result_is_read_in_order() -> None:
    api = _Chunks([["orders", "2025-01"], ["orders", "2025-02"]], [["orders", "2025-03"]], [["orders", "2025-04"]])
    rows = _runner(api).run("SELECT 1")
    assert [r["period"] for r in rows] == ["2025-01", "2025-02", "2025-03", "2025-04"]
    assert all(r["dataset"] == "orders" for r in rows) and api.asked == [("s1", 1), ("s1", 2)]


def test_a_result_of_one_chunk_or_none_asks_for_no_other() -> None:
    one, empty = _Chunks([["orders", "2025-01"]]), _Chunks([])
    assert len(_runner(one).run("SELECT 1")) == 1 and not one.asked
    assert _runner(empty).run("SELECT 1") == [] and not empty.asked


def test_a_truncated_result_is_refused_and_names_the_statement() -> None:
    with pytest.raises(MonitorError, match="statement s1 returned more than one read holds"):
        _runner(_Chunks([["orders", "2025-01"]], truncated=True)).run("SELECT 1")


@pytest.mark.parametrize(
    ("manifest", "said"), [({"total_chunk_count": 2}, "1 of 2 chunks"), ({"total_row_count": 5}, "1 of 5 rows")]
)
def test_a_result_shorter_than_its_manifest_is_refused(manifest: dict[str, int], said: str) -> None:
    with pytest.raises(MonitorError, match=f"statement s1 returned {said}"):
        _runner(_Chunks([["orders", "2025-01"]], **manifest)).run("SELECT 1")


def test_a_chunk_that_names_itself_as_the_next_one_is_refused() -> None:
    api = _Chunks([["orders", "2025-01"]], [["orders", "2025-02"]])
    api.get_statement_result_chunk_n = lambda *_: SimpleNamespace(data_array=[], next_chunk_index=1)  # type: ignore[method-assign]
    with pytest.raises(MonitorError, match="names chunk 1 after chunk 1"):
        _runner(api).run("SELECT 1")


def test_a_chunk_that_cannot_be_read_raises_without_the_words_callers_take_for_a_missing_table() -> None:
    api = _Chunks([["orders", "2025-01"]], [["orders", "2025-02"]], [["orders", "2025-03"]], broken=2)
    with pytest.raises(
        MonitorError, match=r"statement s1: chunk 2 of its result could not be read \(LookupError\)"
    ) as e:
        _runner(api).run("SELECT 1")
    assert isinstance(e.value.__cause__, LookupError)
    assert "not found" not in str(e.value) and "does not exist" not in str(e.value)


def test_the_timeout_also_bounds_the_reading_of_the_chunks() -> None:
    api = _Chunks(*[[["orders", f"2025-0{n}"]] for n in range(1, 6)])
    runner = SqlRunner(
        SimpleNamespace(statement_execution=api), "wh1", parameter=lambda n, v: (n, v),
        timeout_seconds=100, clock=_Clock(),
    )  # fmt: skip
    with pytest.raises(MonitorError, match=r"s1 timed out after 100 s and was cancelled"):
        runner.run("SELECT 1")
    assert api.asked == [("s1", 1)] and api.cancelled == ["s1"]  # the clock moves at each look


@pytest.mark.parametrize(("seconds", "read"), [(99.0, True), (100.0, False)])
def test_a_slow_last_chunk_does_not_pass_the_timeout(seconds: float, read: bool) -> None:  # noqa: FBT001 - a case
    now = [0.0]

    class Slow(_Chunks):
        def get_statement_result_chunk_n(self, statement_id: str, chunk_index: int) -> SimpleNamespace:
            now[0] += seconds
            return super().get_statement_result_chunk_n(statement_id, chunk_index)

    api = Slow([["orders", "2025-01"]], [["orders", "2025-02"]])
    runner = SqlRunner(
        SimpleNamespace(statement_execution=api), "wh1", parameter=lambda n, v: (n, v),
        timeout_seconds=100, clock=lambda: now[0],
    )  # fmt: skip
    if read:
        assert len(runner.run("SELECT 1")) == 2 and not api.cancelled
        return
    with pytest.raises(MonitorError, match=r"s1 timed out after 100 s and was cancelled"):
        runner.run("SELECT 1")
    assert api.cancelled == ["s1"]


def test_a_blank_warehouse_and_an_unsafe_parameter_name_are_refused() -> None:
    with pytest.raises(MonitorError, match="warehouse"):
        SqlRunner(object(), " ")
    with pytest.raises(MonitorError, match="plain name"):
        _runner(_Api(_response("SUCCEEDED"))).run("SELECT 1", {"a b": 1})


def test_write_row_keeps_every_value_out_of_the_statement() -> None:
    row = {"mark_id": "m1", "dataset": "o'rders", "valid_until": "2026-01-01", "reason": ""}
    statement, params = write_row("main.mon.stability_marks", row, ("mark_id", "dataset", "valid_until", "reason"))
    assert statement == (
        "INSERT INTO main.mon.stability_marks (`mark_id`, `dataset`, `valid_until`, `reason`) "
        "VALUES (:mark_id, :dataset, CAST(:valid_until AS DATE), :reason)"
    )
    assert params == {"mark_id": "m1", "dataset": "o'rders", "valid_until": "2026-01-01", "reason": ""}
    assert "o'rders" not in statement
    assert write_row("t", {"valid_until": ""}, ("valid_until",))[1] == {"valid_until": None}
