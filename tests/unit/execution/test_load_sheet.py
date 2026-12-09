"""The load sheet: fresh and stale periods, estimate, ceiling and verdict (synthetic project, fake history)."""

# ruff: noqa: PT018 - dense assertions in synthetic tests

from __future__ import annotations

import subprocess
import textwrap
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING

import pytest

from bricksmith.errors import UsageError
from bricksmith.graph import load_graph
from bricksmith.plan import build_plan, validate_plan
from bricksmith.runner.load import (
    BUILD,
    DO_NOT_RUN,
    FRESH,
    MIN_CEILING,
    REDUCE,
    RUN_VERDICT,
    LoadSheet,
    build_load_sheet,
    git_code_check,
)
from bricksmith.storage.provenance import WriteEvent, WriteProvenance

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from bricksmith.graph import TaskGraph
    from bricksmith.plan import Plan

PROJECT = """
    from bricksmith.tasks import SliceTable


    class Frame:
        dtypes = [("id", "bigint"), ("closing", "date")]


    class MonthlySales(SliceTable):
        schema = {"id": "bigint", "closing": "date"}
        partition_by = "closing"
        period = "month_end"
        reads = ("main.raw.orders",)

        def build(self, ctx):
            return Frame()
"""
ORDERS_PROJECT = """
    from bricksmith.tasks import Task


    class Orders(Task):
        outputs = "orders"

        def run(self, ctx):
            ctx.write("orders", [1])
"""
TASK = "main.sales.monthly_sales"
TABLE = "main.sales.monthly_sales"
ORDERS = "main.raw.orders"
WRITTEN = datetime(2026, 4, 2, tzinfo=UTC)
PERIODS = ("2026-01-31", "2026-02-28", "2026-03-31")


class History:
    def __init__(self, tables: dict[str, list[WriteEvent]]) -> None:
        self.tables = tables

    def history(self, physical: str) -> Sequence[WriteEvent]:
        return self.tables.get(physical, [])


class Rows:
    def __init__(self, present: set[str]) -> None:
        self.present = present

    def has_rows(self, physical: str, column: str, key: str) -> bool:  # noqa: ARG002 - the protocol's signature
        return key in self.present


def write(period: str, *, revision: str = "abc", slice_: str = "", at: datetime = WRITTEN) -> WriteEvent:
    return WriteEvent(at, "WRITE", data=True, provenance=WriteProvenance(TASK, "r9", "fp", revision, period, slice_))


def unchanged(revision: str, path: str) -> bool:  # noqa: ARG001 - the check's signature
    return False


@pytest.fixture
def load_sheet_graph(tmp_path: Path) -> TaskGraph:
    path = tmp_path / "catalogs/main/sales/tables.py"
    path.parent.mkdir(parents=True)
    path.write_text(textwrap.dedent(PROJECT), encoding="utf-8")
    raw = tmp_path / "catalogs/main/raw/orders.py"
    raw.parent.mkdir(parents=True)
    raw.write_text(textwrap.dedent(ORDERS_PROJECT), encoding="utf-8")
    return load_graph(tmp_path)


def plans(load_sheet_graph: TaskGraph) -> tuple[Plan, ...]:
    return tuple(
        build_plan(
            load_sheet_graph,
            roots=[TASK],
            upstream=False,
            period=date.fromisoformat(p),
            period_exact=True,
            partial=True,
        )
        for p in PERIODS
    )


def states(sheet: LoadSheet) -> dict[str, tuple[str, str]]:
    return {p.period: (p.state, p.reason) for t in sheet.tasks for p in t.periods}


def test_a_written_period_with_unchanged_code_and_inputs_is_fresh_and_skipped(load_sheet_graph: TaskGraph) -> None:
    history = History({TABLE: [write(p) for p in PERIODS[:2]]})
    sheet = build_load_sheet(
        plans(load_sheet_graph), load_sheet_graph, history=history, code_changed=unchanged, presence=Rows(set(PERIODS)),
        durations={TASK: 30.0},
    )  # fmt: skip
    found = states(sheet)
    assert found["2026-01-31"][0] == FRESH and found["2026-02-28"][0] == FRESH
    assert found["2026-03-31"] == (BUILD, "no write history")
    task = sheet.tasks[0]
    assert (task.asked, task.fresh, task.build, task.estimate_seconds) == (3, 2, 1, 30.0)
    assert [p.to_run == () for p in sheet.plans] == [True, True, False]
    for plan in sheet.plans:
        validate_plan(plan, load_sheet_graph)
    assert sheet.verdict == RUN_VERDICT and sheet.ceiling_seconds == MIN_CEILING


def test_a_change_in_the_task_code_makes_the_period_stale(load_sheet_graph: TaskGraph) -> None:
    history = History({TABLE: [write(p, revision="old1") for p in PERIODS]})
    seen: list[tuple[str, str]] = []

    def changed(revision: str, path: str) -> bool:
        seen.append((revision, path))
        return revision == "old1"

    sheet = build_load_sheet(
        plans(load_sheet_graph), load_sheet_graph, history=history, code_changed=changed, durations={TASK: 10.0}
    )
    assert {s for s, _ in states(sheet).values()} == {BUILD}
    assert states(sheet)["2026-01-31"][1] == "task code changed since old1"
    assert seen[0] == ("old1", "catalogs/main/sales/tables.py")


def test_a_rewritten_input_makes_the_period_stale(load_sheet_graph: TaskGraph) -> None:
    rewritten = WriteEvent(WRITTEN + timedelta(hours=1), "MERGE", data=True)
    layout = WriteEvent(WRITTEN + timedelta(hours=2), "OPTIMIZE", data=False)
    history = History({TABLE: [write(p) for p in PERIODS], ORDERS: [layout, rewritten]})
    sheet = build_load_sheet(
        plans(load_sheet_graph), load_sheet_graph, history=history, code_changed=unchanged, durations={TASK: 10.0}
    )
    assert states(sheet)["2026-02-28"] == (BUILD, f"input {ORDERS} rewritten since the last write")
    older = History(
        {TABLE: [write(p) for p in PERIODS], ORDERS: [WriteEvent(WRITTEN - timedelta(days=1), "WRITE", data=True)]}
    )
    assert (
        build_load_sheet(plans(load_sheet_graph), load_sheet_graph, history=older, code_changed=unchanged).verdict
        == DO_NOT_RUN
    )


def test_missing_rows_a_sliced_write_and_an_uncommitted_revision_are_built(load_sheet_graph: TaskGraph) -> None:
    history = History({TABLE: [write("2026-01-31", slice_="zone=north"), write("2026-02-28"), write("2026-03-31")]})
    sheet = build_load_sheet(
        plans(load_sheet_graph),
        load_sheet_graph,
        history=history,
        code_changed=git_code_check("."),
        presence=Rows({"2026-01-31"}),
    )
    found = states(sheet)
    assert found["2026-01-31"] == (BUILD, "last write covered only zone=north")
    assert found["2026-02-28"] == (BUILD, "no rows, or a segment rerun left it partial")
    assert git_code_check(".")("abc+dirty", "x.py") and git_code_check(".")("unknown", "x.py")


def test_nothing_to_build_is_do_not_run(load_sheet_graph: TaskGraph) -> None:
    history = History({TABLE: [write(p) for p in PERIODS]})
    sheet = build_load_sheet(plans(load_sheet_graph), load_sheet_graph, history=history, code_changed=unchanged)
    assert (sheet.verdict, sheet.reason, sheet.ceiling_seconds) == (DO_NOT_RUN, "every asked period is fresh", None)


def test_an_unmeasured_task_with_several_periods_is_reduced_and_one_period_runs(load_sheet_graph: TaskGraph) -> None:
    empty = History({})
    sheet = build_load_sheet(plans(load_sheet_graph), load_sheet_graph, history=empty, code_changed=unchanged)
    assert sheet.verdict == REDUCE and sheet.fits == 1 and sheet.unmeasured == (TASK,)
    one = build_load_sheet(
        plans(load_sheet_graph)[:1], load_sheet_graph, history=empty, code_changed=unchanged, budget=900
    )
    assert (one.verdict, one.estimate_seconds, one.ceiling_seconds) == (RUN_VERDICT, None, 900)


def test_the_budget_judges_the_estimate_and_caps_the_ceiling(load_sheet_graph: TaskGraph) -> None:
    empty = History({})
    run = build_load_sheet(
        plans(load_sheet_graph), load_sheet_graph, history=empty, code_changed=unchanged, durations={TASK: 100.0}
    )
    assert (run.estimate_seconds, run.ceiling_seconds, run.timeout_seconds) == (300.0, 600, 600)
    capped = build_load_sheet(
        plans(load_sheet_graph),
        load_sheet_graph,
        history=empty,
        code_changed=unchanged,
        durations={TASK: 100.0},
        budget=400,
        margin=3,
    )
    assert (capped.verdict, capped.ceiling_seconds) == (RUN_VERDICT, 400)
    shrink = build_load_sheet(
        plans(load_sheet_graph),
        load_sheet_graph,
        history=empty,
        code_changed=unchanged,
        durations={TASK: 100.0},
        budget=250,
    )
    assert (shrink.verdict, shrink.fits) == (REDUCE, 2)
    stop = build_load_sheet(
        plans(load_sheet_graph),
        load_sheet_graph,
        history=empty,
        code_changed=unchanged,
        durations={TASK: 100.0},
        budget=50,
    )
    assert (stop.verdict, stop.fits) == (DO_NOT_RUN, 0)
    with pytest.raises(UsageError, match="margin"):
        build_load_sheet(plans(load_sheet_graph), load_sheet_graph, history=empty, code_changed=unchanged, margin=0.5)


def test_the_sheet_round_trips_through_json(load_sheet_graph: TaskGraph) -> None:
    history = History({TABLE: [write("2026-01-31")]})
    sheet = build_load_sheet(
        plans(load_sheet_graph), load_sheet_graph, history=history, code_changed=unchanged, durations={TASK: 5.0}
    )
    again = LoadSheet.from_json(sheet.to_json())
    assert again.to_dict() == sheet.to_dict()
    assert [p.fingerprint for p in again.plans] == [p.fingerprint for p in sheet.plans]
    with pytest.raises(UsageError, match="not a load sheet"):
        LoadSheet.from_json('{"verdict": "run"}')


def test_the_git_check_sees_a_change_in_the_task_file(tmp_path: Path) -> None:
    def git(*args: str) -> str:
        return subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True, text=True).stdout.strip()

    git("init", "-q")
    git("config", "user.email", "t@example.invalid")
    git("config", "user.name", "t")
    (tmp_path / "task.py").write_text("a = 1\n", encoding="utf-8")
    (tmp_path / "other.py").write_text("b = 1\n", encoding="utf-8")
    git("add", ".")
    git("commit", "-q", "-m", "one")
    head = git("rev-parse", "HEAD")
    check = git_code_check(tmp_path)
    (tmp_path / "other.py").write_text("b = 2\n", encoding="utf-8")
    assert not check(head, "task.py")
    (tmp_path / "task.py").write_text("a = 2\n", encoding="utf-8")
    assert check(head, "task.py") and check("0" * 40, "task.py")
