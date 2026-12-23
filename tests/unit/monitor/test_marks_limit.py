"""A history of marks longer than one read keeps its newest rows, and every surface says that older ones are missing."""
# ruff: noqa: PT018 - dense assertions

from __future__ import annotations

import json
import re
from typing import Any

import pytest

from bricksmith.cli.main import main
from bricksmith.monitor.stability import cli
from bricksmith.monitor.stability.ops import Operations

LIMIT = 5000
NOW = "2026-06-01T00:00:00+00:00"
OLD, NEW = "2026-01-01T00:00:00+00:00", "2026-05-01T00:00:00+00:00"


class Warehouse:
    """A SQL runner that honours the ORDER BY and LIMIT of the marks read over rows held in memory."""

    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.rows = rows

    def run(self, statement: str, params: Any = None) -> list[dict[str, Any]]:  # noqa: ANN401, ARG002
        order, limit = re.search(r" ORDER BY (.+) LIMIT (\d+)$", statement).groups()  # pyright: ignore[reportOptionalMemberAccess]
        rows = list(self.rows)
        for key in reversed(order.split(", ")):
            column = re.search(r"`(\w+)`", key).group(1)  # pyright: ignore[reportOptionalMemberAccess]
            rows.sort(key=lambda r, c=column: r[c], reverse=key.endswith("DESC"))
        return rows[: int(limit)]


def _mark(number: int, created_at: str, period: str = "", mark: str = "excluded") -> dict[str, Any]:
    return {
        "mark_id": f"m{number:05d}", "dataset": "orders", "period": period or f"p{number:05d}", "segment": "",
        "column": "", "metric": "", "mark": mark, "reason": "r", "author": "a", "valid_until": None,
        "created_at": created_at,
    }  # fmt: skip


def _ops(rows: list[dict[str, Any]]) -> Operations:
    return Operations(Warehouse(rows), "main.mon", now=lambda: NOW)


def test_the_newest_marks_are_kept_and_the_read_says_that_older_ones_were_left_out() -> None:
    old = [_mark(n, OLD) for n in range(LIMIT)]
    undone, latest = _mark(9001, NEW, "p00007", "unmarked"), _mark(9002, NEW, "2026-04")
    ops = _ops([*old, undone, latest])
    assert [m["period"] for m in ops.marks("orders")] == ["2026-04"]
    assert ops.read_marks("orders").cut == {"since": NEW, "partial": False}


@pytest.mark.parametrize("count", [0, 1, LIMIT])
def test_a_history_that_fits_is_whole_even_at_exactly_the_limit(count: int) -> None:
    read = _ops([_mark(n, OLD) for n in range(count)]).read_marks("orders")
    assert len(read.points) == count and read.cut is None


def test_one_instant_above_the_limit_says_that_it_is_partial() -> None:
    read = _ops([_mark(n, NEW) for n in range(LIMIT + 1)]).read_marks("orders")
    assert len(read.points) == LIMIT and read.cut == {"since": NEW, "partial": True}


@pytest.mark.parametrize(
    ("rows", "text"),
    [
        ([], "0 mark(s) in force on 2026-06-01\n"),
        ([_mark(1, NEW)], "1 mark(s) in force on 2026-06-01\n"),
        (
            [*(_mark(n, OLD) for n in range(LIMIT)), _mark(9001, NEW)],
            f"1 mark(s) in force on 2026-06-01; the ones written before {NEW} were not read\n",
        ),
        (
            [_mark(n, NEW) for n in range(LIMIT + 1)],
            f"5000 mark(s) in force on 2026-06-01; only a part of the ones written at {NEW}, and none older\n",
        ),
    ],
)
def test_the_command_line_says_what_the_limit_left_out(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], rows: list[dict[str, Any]], text: str
) -> None:
    held = _ops(rows)
    monkeypatch.setattr(cli, "_ops", lambda _args: held)
    argv = ["stability", "marks", "--warehouse", "wh1", "--scope", "main.mon", "--as-of", "2026-06-01"]
    assert main(argv) == 0
    assert (capsys.readouterr().out + "\n").startswith(text)
    assert main([*argv, "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["cut"] == held.read_marks().cut
