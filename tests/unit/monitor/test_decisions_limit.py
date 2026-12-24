"""The reads of the decisions and of the index of series say when a limit left rows out, for both monitors."""

from __future__ import annotations

import argparse
import re
from typing import Any

import pytest

from bricksmith.monitor.model.ops import ModelOperations
from bricksmith.monitor.operations import SERIES_LIMIT, SeriesRead
from bricksmith.monitor.stability import cli
from bricksmith.monitor.stability.ops import Operations

OLD, NEW = "2026-01-01T00:00:00+00:00", "2026-05-01T00:00:00+00:00"
MONITORS = [(Operations, "dataset"), (ModelOperations, "model")]


class Warehouse:
    """A SQL runner that honours the ORDER BY and LIMIT of a read over rows held in memory."""

    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.rows, self.statements = rows, 0

    def run(self, statement: str, params: Any = None) -> list[dict[str, Any]]:  # noqa: ANN401, ARG002
        self.statements += 1
        found = re.search(r" ORDER BY (.+) LIMIT (\d+)$", statement)
        assert found is not None
        rows = list(self.rows)
        for key in reversed(found.group(1).split(", ")):
            column = key.split("`")[1]
            rows.sort(key=lambda r, c=column: r[c], reverse=key.endswith("DESC"))
        return rows[: int(found.group(2))]


def _action(number: int, created_at: str) -> dict[str, Any]:
    return {"action_id": f"a{number:05d}", "alert_id": f"x{number}", "action": "analysis", "created_at": created_at}


@pytest.mark.parametrize(("build", "_entity"), MONITORS)
def test_the_newest_decisions_are_kept_newest_first_and_the_read_says_since_when(build: Any, _entity: str) -> None:  # noqa: ANN401
    sql = Warehouse([*(_action(n, OLD) for n in range(SERIES_LIMIT)), _action(9001, NEW), _action(9002, NEW)])
    read = build(sql, "main.mon").read_actions("a")
    assert [r["action_id"] for r in read.points] == ["a09002", "a09001"]
    assert read.cut == {"since": NEW, "partial": False}
    assert sql.statements == 1
    whole = build(Warehouse([_action(n, OLD) for n in range(SERIES_LIMIT)]), "main.mon")
    assert whole.read_actions().cut is None
    assert len(whole.actions()) == SERIES_LIMIT


@pytest.mark.parametrize(("build", "entity"), MONITORS)
@pytest.mark.parametrize(("extra", "cut"), [(0, None), (1, {"limit": SERIES_LIMIT})])
def test_the_index_of_series_says_that_it_goes_on(build: Any, entity: str, extra: int, cut: object) -> None:  # noqa: ANN401
    rows = [{entity: "a", "column": f"c{n:05d}", "metric": "psi", "segment": ""} for n in range(SERIES_LIMIT + extra)]
    ops = build(Warehouse(rows), "main.mon", serving=True)
    read = ops.read_series_index()
    assert (len(read.rows), read.cut) == (SERIES_LIMIT, cut)
    assert ops.series_index() == read.rows


@pytest.mark.parametrize(("build", "entity"), MONITORS)
def test_the_latest_decision_of_each_alert_has_no_limit(build: Any, entity: str) -> None:  # noqa: ANN401
    calls: list[tuple[str, dict[str, Any]]] = []

    class Runner:
        def run(self, statement: str, params: Any = None) -> list[dict[str, Any]]:  # noqa: ANN401
            calls.append((statement, params))
            return []

    ops = build(Runner(), "main.mon")
    ops.latest_decisions()
    ops.latest_decisions("a")
    assert [params for _, params in calls] == [{}, {entity: "a"}]
    assert all("LIMIT" not in statement for statement, _ in calls)
    assert f"WHERE `{entity}` = :{entity}" in calls[1][0]


def test_the_command_line_says_that_older_decisions_were_left_out(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    class Fake:
        def read_actions(self, _name: str | None) -> SeriesRead:
            return SeriesRead([_action(1, NEW)], NEW)

    monkeypatch.setattr(cli, "_ops", lambda _args: Fake())
    cli._actions(argparse.Namespace(queue=False, dataset=None, json=False))  # noqa: SLF001
    assert f"1 action(s); the ones written before {NEW} were not read" in capsys.readouterr().out
