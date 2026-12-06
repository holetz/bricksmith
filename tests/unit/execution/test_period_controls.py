"""Period backfill controls: declared start, presence skipping, batching and the gap report."""

from __future__ import annotations

import json
import textwrap
from datetime import date
from typing import TYPE_CHECKING

import pytest

from bricksmith.cli.main import main
from bricksmith.context import ExecutionContext
from bricksmith.errors import EXIT_OK, EXIT_USAGE, ValidationError
from bricksmith.graph import load_graph
from bricksmith.plan import Plan, build_plan, validate_plan
from bricksmith.runner import InMemoryTableIO, apply_plan, run_entrypoint
from bricksmith.storage.spark import SparkTableIO
from bricksmith.tasks import SliceTable

if TYPE_CHECKING:
    from pathlib import Path

    from bricksmith.graph import TaskGraph

PROJECT = """
    from bricksmith.tasks import SliceTable, Task


    class Frame:
        dtypes = [("id", "bigint"), ("closing", "date")]


    class MonthlySales(SliceTable):
        schema = {"id": "bigint", "closing": "date"}
        partition_by = "closing"
        period = "month_end"
        period_start = "2026-03-15"

        def build(self, ctx):
            return Frame()
"""
MONTHLY = "main.sales.monthly_sales"
CTX = ExecutionContext(environment="test", parameters={})
OPEN_PROJECT = PROJECT.replace('        period_start = "2026-03-15"\n', "")


class PresenceIO(InMemoryTableIO):
    """In-memory I/O that knows which period slices already hold rows and records every inspection."""

    def __init__(self, present: set[tuple[str, str]]) -> None:
        super().__init__()
        self.present = present
        self.inspected: list[tuple[str, str, str]] = []
        self.slices: list[object] = []

    def has_rows(self, physical: str, column: str, key: str) -> bool:
        self.inspected.append((physical, column, key))
        return (physical, key) in self.present

    def write(self, physical: str, data: object, *, operation: str, options: object = None) -> None:
        super().write(physical, data, operation=operation, options=options)  # pyright: ignore[reportArgumentType]
        if isinstance(options, dict) and "partitions" in options:
            self.slices.append(options["partitions"])


def write_project(root: Path, source: str = PROJECT) -> Path:
    path = root / "catalogs/main/sales/tables.py"
    path.parent.mkdir(parents=True)
    path.write_text(textwrap.dedent(source), encoding="utf-8")
    return root


@pytest.fixture
def graph(tmp_path: Path) -> TaskGraph:
    return load_graph(write_project(tmp_path))


def test_a_period_before_the_declared_start_is_refused(graph: TaskGraph) -> None:
    plan = build_plan(graph, period=date(2026, 2, 10))
    assert [i.code for i in plan.errors] == ["period_before_start"]
    message = plan.errors[0].message
    assert "2026-02-28" in message
    assert "2026-03-15" in message


def test_the_period_that_contains_the_start_is_allowed(graph: TaskGraph) -> None:
    assert not build_plan(graph, period=date(2026, 3, 20)).errors
    assert not build_plan(graph, period=date(2026, 4, 20)).errors


def test_a_default_period_before_the_start_is_refused(graph: TaskGraph) -> None:
    assert [i.code for i in build_plan(graph, today=date(2026, 3, 20)).errors] == ["period_before_start"]
    assert not build_plan(graph, today=date(2026, 5, 2)).errors


def test_a_range_step_that_skips_the_task_is_not_refused(graph: TaskGraph) -> None:
    plan = build_plan(graph, period=date(2026, 2, 10), period_exact=True)
    assert not plan.errors


def test_the_start_travels_in_the_declared_period(graph: TaskGraph) -> None:
    options = build_plan(graph, period=date(2026, 4, 1)).entry(MONTHLY).targets[0].options
    assert options["partitions"] == [{"closing": "2026-04-30"}]
    node = graph.task(MONTHLY)
    assert node.metadata["period"] == {"column": "closing", "lag": 1, "start": "2026-03-15", "type": "month_end"}


@pytest.mark.parametrize(
    ("attributes", "message"),
    [
        ({"partition_by": "closing", "period": "day", "period_start": "March"}, "period_start"),
        ({"partition_by": "closing", "period": "day", "period_start": "2026-13-01"}, "period_start"),
        ({"partition_by": "closing", "period_start": "2026-03-01"}, "period_start needs period"),
    ],
)
def test_an_invalid_period_start_is_refused_at_declaration(attributes: dict[str, object], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        type("Bad", (SliceTable,), {"schema": {"id": "bigint", "closing": "date"}, **attributes})


@pytest.fixture
def open_graph(tmp_path: Path) -> TaskGraph:
    return load_graph(write_project(tmp_path, OPEN_PROJECT))


def actions(plan: Plan) -> dict[str, tuple[str, str]]:
    return {e.task_id: (e.action, e.reason) for e in plan.entries}


def test_skip_present_marks_only_periods_with_rows(open_graph: TaskGraph) -> None:
    io = PresenceIO({(MONTHLY, "2026-04-30")})
    skipped = build_plan(open_graph, period=date(2026, 4, 10), inspector=io)
    assert actions(skipped) == {MONTHLY: ("skip", "period 2026-04-30 already has rows")}
    assert skipped.selection.present == (f"{MONTHLY}@2026-04-30",)
    assert io.inspected == [(MONTHLY, "closing", "2026-04-30")]
    assert actions(build_plan(open_graph, period=date(2026, 5, 10), inspector=io)) == {MONTHLY: ("run", "selected")}


def test_force_overrides_presence(open_graph: TaskGraph) -> None:
    io = PresenceIO({(MONTHLY, "2026-04-30")})
    plan = build_plan(open_graph, period=date(2026, 4, 10), inspector=io, force=True)
    assert actions(plan) == {MONTHLY: ("run", "selected")}
    assert not io.inspected
    assert "present" not in plan.selection.to_dict()


def test_a_plan_without_the_option_keeps_its_fingerprint_shape(open_graph: TaskGraph) -> None:
    plan = build_plan(open_graph, period=date(2026, 4, 10))
    assert "present" not in plan.selection.to_dict()
    assert Plan.from_json(plan.to_json()) == plan


def test_a_reviewed_skip_plan_is_not_stale_and_writes_nothing_for_the_skipped_period(
    open_graph: TaskGraph, tmp_path: Path
) -> None:
    io = PresenceIO({(MONTHLY, "2026-04-30")})
    plan = build_plan(open_graph, period=date(2026, 4, 10), inspector=io)
    reread = Plan.from_json(plan.to_json())
    validate_plan(reread, open_graph)
    report = apply_plan(reread, open_graph, project_root=tmp_path, execution=CTX, table_io=io)
    assert report.ok
    assert [(r.state, r.reason) for r in report.results] == [("skipped", "period 2026-04-30 already has rows")]
    assert io.writes == []


def entrypoint(root: Path, *extra: str, io: InMemoryTableIO) -> int:
    return run_entrypoint(["--project", str(root), *extra], table_io=io)


def test_the_entrypoint_skips_written_periods_of_a_range(tmp_path: Path) -> None:
    root = write_project(tmp_path, OPEN_PROJECT)
    io = PresenceIO({(MONTHLY, "2026-04-30")})
    assert entrypoint(root, "--period", "2026-03-01..2026-05-31", "--skip-present", io=io) == EXIT_OK
    assert io.slices == [[{"closing": "2026-03-31"}], [{"closing": "2026-05-31"}]]


def test_the_entrypoint_force_rewrites_written_periods(tmp_path: Path) -> None:
    root = write_project(tmp_path, OPEN_PROJECT)
    io = PresenceIO({(MONTHLY, "2026-04-30")})
    assert entrypoint(root, "--period", "2026-04-01", "--skip-present", "--force", io=io) == EXIT_OK
    assert io.slices == [[{"closing": "2026-04-30"}]]


def test_skip_present_needs_a_backend_that_can_inspect(tmp_path: Path) -> None:
    root = write_project(tmp_path, OPEN_PROJECT)
    assert entrypoint(root, "--period", "2026-04-01", "--skip-present", io=InMemoryTableIO()) == EXIT_USAGE


def test_run_plan_lists_the_skip_with_its_reason_as_json(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    root = write_project(tmp_path, OPEN_PROJECT)
    io = PresenceIO({(MONTHLY, "2026-04-30")})
    monkeypatch.setattr("bricksmith.runner.service.default_table_io", lambda _context: io)
    code = main(["run", "plan", "--project", str(root), "--period", "2026-04-10", "--skip-present", "--json"])
    assert code == EXIT_OK
    entry = json.loads(capsys.readouterr().out)["entries"][0]
    assert (entry["action"], entry["reason"]) == ("skip", "period 2026-04-30 already has rows")


def test_a_reviewed_plan_refuses_skip_present(tmp_path: Path, open_graph: TaskGraph) -> None:
    root = tmp_path
    plan_file = tmp_path / "plan.json"
    plan_file.write_text(build_plan(open_graph, period=date(2026, 4, 10)).to_json(), encoding="utf-8")
    code = entrypoint(root, "--plan", str(plan_file), "--skip-present", io=PresenceIO(set()))
    assert code == EXIT_USAGE


class FakeSession:
    """Records the SQL a presence read sends; ``rows`` answers every query."""

    def __init__(self, *, exists: bool, rows: list[object]) -> None:
        self.exists = exists
        self.rows = rows
        self.sql_text: list[str] = []
        self.catalog = self

    def tableExists(self, name: str) -> bool:  # noqa: N802 - the Spark catalog API
        return self.exists and name == MONTHLY

    def sql(self, text: str) -> FakeSession:
        self.sql_text.append(text)
        return self

    def collect(self) -> list[object]:
        return self.rows


def test_the_spark_inspector_reads_one_filtered_row() -> None:
    session = FakeSession(exists=True, rows=[(1,)])
    assert SparkTableIO(session).has_rows(MONTHLY, "closing", "2026-04-30")
    assert session.sql_text == ["SELECT 1 FROM `main`.`sales`.`monthly_sales` WHERE `closing` = '2026-04-30' LIMIT 1"]
    assert not SparkTableIO(FakeSession(exists=True, rows=[])).has_rows(MONTHLY, "closing", "2026-04-30")
    missing = FakeSession(exists=False, rows=[(1,)])
    assert not SparkTableIO(missing).has_rows(MONTHLY, "closing", "2026-04-30")
    assert not missing.sql_text
