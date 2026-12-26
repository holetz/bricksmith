"""The model replay over more rows than one read brings: what it judges and what it says it left out.

The reads run on SQLite, so the order and the limit of every statement are applied by a real engine.
"""
# ruff: noqa: PT018 - dense assertions

from __future__ import annotations

import sqlite3
from typing import Any

import pytest

from bricksmith.monitor.model import ops as ops_module
from bricksmith.monitor.model.ops import ModelOperations
from bricksmith.monitor.model.tables import ACTIONS, RESULTS, RUNS, SCHEMAS

NOW = "2026-02-01T10:00:00+00:00"
_TYPES = {"DOUBLE": "REAL", "INT": "INTEGER", "BIGINT": "INTEGER"}


class Warehouse:
    """The replay's three tables on SQLite; values come back as text, as the warehouse returns them."""

    def __init__(self) -> None:
        self.db = sqlite3.connect(":memory:")
        for kind in (RESULTS, RUNS, ACTIONS):
            columns = ", ".join(f"`{c}` {_TYPES.get(t, 'TEXT')}" for c, t in SCHEMAS[kind].items())
            self.db.execute(f"CREATE TABLE model_monitoring_{kind} ({columns})")

    def add(self, kind: str, rows: list[dict[str, Any]]) -> None:
        names = list(SCHEMAS[kind])
        columns = ", ".join(f"`{c}`" for c in names)
        marks = ", ".join("?" * len(names))
        self.db.executemany(
            f"INSERT INTO model_monitoring_{kind} ({columns}) VALUES ({marks})",  # noqa: S608 - schema names
            ([row.get(c) for c in names] for row in rows),
        )

    def run(self, statement: str, params: Any = None) -> list[dict[str, Any]]:  # noqa: ANN401
        cursor = self.db.execute(statement.replace("main.mon.", ""), dict(params or {}))
        names = [d[0] for d in cursor.description]
        return [{n: None if v is None else str(v) for n, v in zip(names, row, strict=True)} for row in cursor]


def _period(number: int) -> str:
    return f"P{number:05d}"


def _result(number: int, *, column: str = "score", light: str = "green", run: str = "r") -> dict[str, Any]:
    return {
        "model": "m", "model_version": "1", "run_id": run, "monitoring_period": _period(number),
        "period_date": _period(number), "data_period": _period(number), "segment": "", "column": column,
        "metric": "psi", "family": "score_psi", "value": 0.3 if light == "red" else 0.01, "light": light,
        "light_rank": 3 if light == "red" else 1, "rows": 500, "reason": "", "direction": "higher_is_worse",
        "computed_at": "2026-01-01",
    }  # fmt: skip


def _run(run: str, finished: str = "2026-01-01T00:00:00+00:00") -> dict[str, Any]:
    return {"run_id": run, "model": "m", "status": "success", "finished_at": finished, "started_at": finished}


def _finished(number: int) -> str:
    return f"2026-01-01T{number // 3600:02d}:{number // 60 % 60:02d}:{number % 60:02d}+00:00"


def _ops(warehouse: Warehouse) -> ModelOperations:
    return ModelOperations(warehouse, "main.mon", now=lambda: NOW)


def _grid(periods: int, series: int) -> list[dict[str, Any]]:
    """``periods`` x ``series`` green results, with one red in the oldest and one in the newest period."""
    rows = [_result(p, column=f"c{s}") for p in range(1, periods + 1) for s in range(series)]
    rows[0] = _result(1, column="c0", light="red")
    rows[-1] = _result(periods, column=f"c{series - 1}", light="red")
    return rows


@pytest.mark.parametrize("extra", [0, 1], ids=["at the limit", "one past it"])
def test_results_are_read_newest_first_and_a_cut_is_said(extra: int) -> None:
    warehouse = Warehouse()
    rows = _grid(1000, 100)
    assert len(rows) == ops_module._RESULT_LIMIT  # noqa: SLF001
    warehouse.add(RESULTS, rows + [_result(1001)] * extra)
    warehouse.add(RUNS, [_run("r")])
    read = _ops(warehouse).read_replay("m")
    periods = {a["monitoring_period"] for a in read.alerts}
    assert _period(1000) in periods  # the newest red is judged either way
    if extra:
        # the oldest period was split by the limit: none of it is judged, and the next one is the first read whole
        assert read.cut == {"since": _period(2), "partial": False} and _period(1) not in periods
    else:
        assert read.cut is None and _period(1) in periods
    assert read.decisions_cut is None


@pytest.mark.parametrize("extra", [0, 1], ids=["at the limit", "one past it"])
def test_a_period_longer_than_one_read_is_said_to_be_read_in_part(extra: int) -> None:
    warehouse = Warehouse()
    warehouse.add(RESULTS, [_result(1, column=f"c{s}") for s in range(ops_module._RESULT_LIMIT + extra)])  # noqa: SLF001
    warehouse.add(RUNS, [_run("r")])
    read = _ops(warehouse).read_replay("m")
    assert read.cut == ({"since": _period(1), "partial": True} if extra else None) and read.alerts == []


@pytest.mark.parametrize("extra", [0, 1], ids=["at the limit", "one past it"])
def test_runs_left_out_cut_the_periods_they_judged(extra: int) -> None:
    warehouse = Warehouse()
    total = ops_module.SERIES_LIMIT + extra
    warehouse.add(RESULTS, [_result(n, run=f"r{n}", light="red" if n in (1, total) else "green")
                            for n in range(1, total + 1)])  # fmt: skip
    warehouse.add(RUNS, [_run(f"r{n}", _finished(n)) for n in range(1, total + 1)])
    read = _ops(warehouse).read_replay("m")
    periods = {a["monitoring_period"] for a in read.alerts}
    assert _period(total) in periods
    assert read.cut == ({"since": _period(2), "partial": False} if extra else None)
    assert (_period(1) in periods) is not bool(extra)


def test_a_superseded_run_left_out_cuts_nothing() -> None:
    warehouse = Warehouse()
    total = ops_module.SERIES_LIMIT
    warehouse.add(RESULTS, [_result(n, run=f"r{n}") for n in range(1, total + 1)] + [_result(1, run="old")])
    warehouse.add(RUNS, [_run("old", "2025-01-01T00:00:00+00:00")])
    warehouse.add(RUNS, [_run(f"r{n}", _finished(n)) for n in range(1, total + 1)])
    assert _ops(warehouse).read_replay("m").cut is None


def test_a_newest_period_whose_run_was_not_read_is_not_said_to_be_read_whole() -> None:
    warehouse = Warehouse()
    total = ops_module.SERIES_LIMIT + 1
    warehouse.add(RESULTS, [_result(1, run="r1"), _result(2, run="old", light="red")])
    warehouse.add(RUNS, [_run("old", "2025-01-01T00:00:00+00:00")])
    warehouse.add(RUNS, [_run(f"r{n}", _finished(n)) for n in range(1, total)])
    read = _ops(warehouse).read_replay("m")
    assert read.cut == {"since": _period(2), "partial": True} and read.alerts == []


@pytest.mark.parametrize("extra", [0, 1], ids=["at the limit", "one past it"])
def test_actions_are_read_newest_first_and_a_cut_is_said(extra: int) -> None:
    warehouse = Warehouse()
    warehouse.add(RESULTS, [_result(1, light="red")])
    warehouse.add(RUNS, [_run("r")])
    alert = _ops(warehouse).replay("m")[0]["alert_id"]
    total = ops_module.SERIES_LIMIT + extra
    actions = [
        {"action_id": f"a{n:05d}", "model": "m", "alert_id": "other", "action": "analysis", "created_at": _finished(n)}
        for n in range(1, total)
    ]
    newest = {"action_id": "z", "model": "m", "alert_id": alert, "action": "closed", "created_at": _finished(total)}
    warehouse.add(ACTIONS, [*actions, newest])
    read = _ops(warehouse).read_replay("m")
    assert read.alerts[0]["state"] == "closed" and read.cut is None
    assert read.decisions_cut == ({"since": _finished(2), "partial": False} if extra else None)


def _series(column: str, lights: str) -> list[dict[str, Any]]:
    words = {"g": "green", "r": "red"}
    return [_result(n, column=column, light=words[c]) for n, c in enumerate(lights, start=1)]


def test_an_alert_that_depends_on_periods_left_out_says_what_it_could_not_see(monkeypatch: pytest.MonkeyPatch) -> None:
    warehouse = Warehouse()
    # period 1 is left out; in what is read, `late` opens after three greens and `early` right away
    warehouse.add(RESULTS, _series("early", "r" + "rr" + "g" * 13) + _series("late", "g" + "ggg" + "g" * 9 + "rrg"))
    warehouse.add(RUNS, [_run("r")])
    monkeypatch.setattr(ops_module, "_RESULT_LIMIT", 31)
    read = _ops(warehouse).read_replay("m")
    assert read.cut == {"since": _period(2), "partial": False}
    spans = {a["column"]: a for a in read.alerts if a["kind"] == "persistence"}
    assert spans["early"]["unseen"] == ["start", "recurrence"]
    assert "unseen" not in spans["late"]  # three greens closed whatever was open, and twelve periods passed
    assert all("unseen" not in a for a in read.alerts if a["kind"] == "light")  # one period is all a light needs
    plain = _ops(warehouse).replay("m")
    assert [a["alert_id"] for a in plain] == [a["alert_id"] for a in read.alerts]
    assert all("unseen" not in a for a in plain)
    monkeypatch.setattr(ops_module, "_RESULT_LIMIT", 100)
    whole = _ops(warehouse).read_replay("m")
    assert whole.cut is None and all("unseen" not in a for a in whole.alerts)
    assert set(whole.alerts[0]) == set(plain[0])


def test_an_alert_soon_after_the_first_period_read_may_be_a_recurrence(monkeypatch: pytest.MonkeyPatch) -> None:
    warehouse = Warehouse()
    warehouse.add(RESULTS, _series("score", "g" + "gggrr"))
    warehouse.add(RUNS, [_run("r")])
    monkeypatch.setattr(ops_module, "_RESULT_LIMIT", 5)
    span = next(a for a in _ops(warehouse).read_replay("m").alerts if a["kind"] == "persistence")
    assert span["unseen"] == ["recurrence"]
