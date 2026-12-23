"""A series longer than one read keeps its newest periods, whole, in both monitors, the API and the command line."""
# ruff: noqa: PT018 - dense assertions

from __future__ import annotations

import json
import re
from typing import Any

import pytest

from bricksmith.cli.main import main
from bricksmith.monitor.model.ops import ModelOperations
from bricksmith.monitor.stability import cli
from bricksmith.monitor.stability.ops import Operations

LIMIT = 5000
MONITORS = [(Operations, "period", "status_rank"), (ModelOperations, "monitoring_period", "light_rank")]


class Warehouse:
    """A SQL runner that honours the ORDER BY and LIMIT of a series read over rows held in memory."""

    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.rows = rows

    def run(self, statement: str, params: Any = None) -> list[dict[str, Any]]:  # noqa: ANN401, ARG002
        order, limit = re.search(r" ORDER BY (.+) LIMIT (\d+)$", statement).groups()  # pyright: ignore[reportOptionalMemberAccess]
        rows = list(self.rows)
        for key in reversed(order.split(", ")):
            column = re.search(r"`(\w+)`", key).group(1)  # pyright: ignore[reportOptionalMemberAccess]
            rows.sort(key=lambda r, c=column: r[c], reverse=key.endswith("DESC"))
        return rows[: int(limit)]


def _rows(period: str, rank: str, counts: dict[str, int]) -> list[dict[str, Any]]:
    """``counts`` points per period; the last point of each period is the red one."""
    return [
        {period: name, "period_date": f"{name}-01", rank: 2 if i == count - 1 else 0, "metric": f"m{i}"}
        for name, count in counts.items()
        for i in range(count)
    ]


@pytest.mark.parametrize(("build", "period", "rank"), MONITORS)
def test_a_limited_series_keeps_its_newest_periods_whole_and_in_ascending_order(
    build: Any,  # noqa: ANN401
    period: str,
    rank: str,
) -> None:
    ops = build(Warehouse(_rows(period, rank, {"2025-11": 2000, "2025-12": 3000, "2026-01": 2500})), "main.mon")
    periods = [r[period] for r in ops.series("orders")]
    assert periods[-1] == "2026-01" and periods == sorted(periods)
    assert len(periods) == 2500  # 2025-12 did not fit whole: half a period would pass for all of it
    read = ops.read_series("orders")
    assert read.cut == {"since": "2026-01", "partial": False}


@pytest.mark.parametrize(("build", "period", "rank"), MONITORS)
@pytest.mark.parametrize("newest", [1, 3000])
def test_a_series_that_fits_is_whole_even_at_exactly_the_limit(
    build: Any,  # noqa: ANN401
    period: str,
    rank: str,
    newest: int,
) -> None:
    ops = build(Warehouse(_rows(period, rank, {"2025-12": 2000, "2026-01": newest})), "main.mon")
    read = ops.read_series("orders")
    assert len(read.points) == 2000 + newest and read.cut is None


@pytest.mark.parametrize(("build", "period", "rank"), MONITORS)
def test_one_period_above_the_limit_keeps_its_worst_readings_and_says_it_is_partial(
    build: Any,  # noqa: ANN401
    period: str,
    rank: str,
) -> None:
    ops = build(Warehouse(_rows(period, rank, {"2025-12": 10, "2026-01": LIMIT + 7})), "main.mon")
    read = ops.read_series("orders")
    assert len(read.points) == LIMIT and any(r[rank] == 2 for r in read.points)
    assert read.cut == {"since": "2026-01", "partial": True}


@pytest.mark.parametrize(
    ("counts", "text"),
    [
        ({"2026-01": 3}, "3 point(s) of orders\n"),
        ({"2025-12": LIMIT, "2026-01": 3}, "3 point(s) of orders; older than 2026-01 left out\n"),
        ({"2026-01": LIMIT + 1}, "5000 point(s) of orders; only the worst of period 2026-01\n"),
    ],
)
def test_the_command_line_says_what_the_limit_left_out(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], counts: dict[str, int], text: str
) -> None:
    held = Operations(Warehouse(_rows("period", "status_rank", counts)), "main.mon")
    monkeypatch.setattr(cli, "_ops", lambda _args: held)
    argv = ["stability", "series", "--warehouse", "wh1", "--scope", "main.mon", "--dataset", "orders"]
    assert main(argv) == 0
    assert capsys.readouterr().out.startswith(text)
    assert main([*argv, "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["cut"] == held.read_series("orders").cut
