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
from bricksmith.plan import Plan, build_batch_plan, build_plan, validate_plan
from bricksmith.runner import InMemoryTableIO, apply_plan, run_entrypoint
from bricksmith.runner.replay import replay_plan
from bricksmith.storage.spark import SparkTableIO
from bricksmith.tasks import SliceTable

if TYPE_CHECKING:
    from pathlib import Path

    from bricksmith.graph import TaskGraph
    from bricksmith.runner.report import RunReport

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
def period_controls_graph(tmp_path: Path) -> TaskGraph:
    return load_graph(write_project(tmp_path))


def test_a_period_before_the_declared_start_is_refused(period_controls_graph: TaskGraph) -> None:
    plan = build_plan(period_controls_graph, period=date(2026, 2, 10))
    assert [i.code for i in plan.errors] == ["period_before_start"]
    message = plan.errors[0].message
    assert "2026-02-28" in message
    assert "2026-03-15" in message


def test_the_period_that_contains_the_start_is_allowed(period_controls_graph: TaskGraph) -> None:
    assert not build_plan(period_controls_graph, period=date(2026, 3, 20)).errors
    assert not build_plan(period_controls_graph, period=date(2026, 4, 20)).errors


def test_a_default_period_before_the_start_is_refused(period_controls_graph: TaskGraph) -> None:
    assert [i.code for i in build_plan(period_controls_graph, today=date(2026, 3, 20)).errors] == [
        "period_before_start"
    ]
    assert not build_plan(period_controls_graph, today=date(2026, 5, 2)).errors


def test_a_range_step_that_skips_the_task_is_not_refused(period_controls_graph: TaskGraph) -> None:
    plan = build_plan(period_controls_graph, period=date(2026, 2, 10), period_exact=True)
    assert not plan.errors


def test_the_start_travels_in_the_declared_period(period_controls_graph: TaskGraph) -> None:
    options = build_plan(period_controls_graph, period=date(2026, 4, 1)).entry(MONTHLY).targets[0].options
    assert options["partitions"] == [{"closing": "2026-04-30"}]
    node = period_controls_graph.task(MONTHLY)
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


BATCH_PROJECT = """
    from bricksmith.tasks import SliceTable, Task


    class Frame:
        dtypes = [("id", "bigint"), ("closing", "date")]


    class Lookup(Task):
        outputs = "lookup"
        operations = ("overwrite",)

        def run(self, ctx):
            ctx.write("lookup", ctx.period)


    class MonthlySales(SliceTable):
        schema = {"id": "bigint", "closing": "date"}
        partition_by = "closing"
        period = "month_end"
        reads = ("lookup",)

        def build(self, ctx):
            return Frame()


    class Summary(Task):
        outputs = "summary"
        operations = ("overwrite",)
        reads = ("monthly_sales",)

        def run(self, ctx):
            ctx.write("summary", None)
"""
RANGE = ("--period", "2026-01-01..2026-05-31")


def batch_graph(root: Path) -> TaskGraph:
    return load_graph(write_project(root, BATCH_PROJECT))


def test_one_end_is_the_plain_range_step(tmp_path: Path) -> None:
    graph = batch_graph(tmp_path)
    plain = build_plan(graph, period=date(2026, 1, 31), period_exact=True)
    assert build_batch_plan(graph, [date(2026, 1, 31)]) == plain


def test_a_batch_plan_holds_one_entry_per_period_and_wires_dependencies(tmp_path: Path) -> None:
    graph = batch_graph(tmp_path)
    plan = build_batch_plan(graph, [date(2026, 1, 31), date(2026, 2, 28), date(2026, 3, 31)])
    ids = [e.task_id for e in plan.entries]
    assert ids == [
        "main.sales.lookup",
        f"{MONTHLY}@2026-01-31",
        f"{MONTHLY}@2026-02-28",
        f"{MONTHLY}@2026-03-31",
        "main.sales.summary",
    ]
    deps = {e.task_id: e.depends_on for e in plan.entries}
    assert deps[f"{MONTHLY}@2026-02-28"] == ("main.sales.lookup", f"{MONTHLY}@2026-01-31")
    assert deps["main.sales.summary"] == (
        f"{MONTHLY}@2026-01-31",
        f"{MONTHLY}@2026-02-28",
        f"{MONTHLY}@2026-03-31",
    )
    assert plan.selection.batch == ("2026-01-31", "2026-02-28", "2026-03-31")
    assert not plan.selection.period
    assert not plan.errors
    assert [e.period.key for e in plan.entries if e.period] == ["2026-01-31", "2026-02-28", "2026-03-31"]


def test_a_batch_plan_round_trips_validates_and_runs_every_period(tmp_path: Path) -> None:
    graph = batch_graph(tmp_path)
    plan = build_batch_plan(graph, [date(2026, 1, 31), date(2026, 2, 28), date(2026, 3, 31)])
    reread = Plan.from_json(plan.to_json())
    validate_plan(reread, graph)
    io = PresenceIO(set())
    report = apply_plan(reread, graph, project_root=tmp_path, execution=CTX, table_io=io)
    assert report.ok
    assert io.slices == [[{"closing": "2026-01-31"}], [{"closing": "2026-02-28"}], [{"closing": "2026-03-31"}]]
    assert [r.period for r in report.results if r.period] == ["2026-01-31", "2026-02-28", "2026-03-31"]


def test_a_batch_plan_skips_present_periods_and_stays_valid(tmp_path: Path) -> None:
    graph = batch_graph(tmp_path)
    io = PresenceIO({(MONTHLY, "2026-02-28")})
    plan = build_batch_plan(graph, [date(2026, 1, 31), date(2026, 2, 28)], inspector=io)
    states = {e.task_id: e.action for e in plan.entries}
    assert states[f"{MONTHLY}@2026-02-28"] == "skip"
    assert states[f"{MONTHLY}@2026-01-31"] == "run"
    validate_plan(Plan.from_json(plan.to_json()), graph)


@pytest.mark.parametrize(("batch", "plans"), [(1, 5), (2, 3), (3, 2), (5, 1), (9, 1)])
def test_batch_yields_ceil_of_periods_over_n_plans(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], batch: int, plans: int
) -> None:
    root = write_project(tmp_path, BATCH_PROJECT)
    assert main(["run", "plan", "--project", str(root), *RANGE, "--batch", str(batch), "--json"]) == EXIT_OK
    out = json.loads(capsys.readouterr().out)
    found = out if isinstance(out, list) else [out]
    assert len(found) == plans


def test_batch_applies_in_order_through_the_entrypoint(tmp_path: Path) -> None:
    root = write_project(tmp_path, BATCH_PROJECT)
    io = PresenceIO(set())
    assert entrypoint(root, *RANGE, "--batch", "2", io=io) == EXIT_OK
    assert [s[0]["closing"] for s in io.slices if isinstance(s, list)] == [
        "2026-01-31",
        "2026-02-28",
        "2026-03-31",
        "2026-04-30",
        "2026-05-31",
    ]


@pytest.mark.parametrize("extra", [["--batch", "2", "--period", "2026-03-01"], ["--batch", "-1", *RANGE]])
def test_batch_needs_a_positive_number_and_a_range(tmp_path: Path, extra: list[str]) -> None:
    root = write_project(tmp_path, BATCH_PROJECT)
    assert entrypoint(root, *extra, io=PresenceIO(set())) == EXIT_USAGE


def test_replay_of_a_batch_plan_roots_on_task_ids(tmp_path: Path) -> None:
    graph = batch_graph(tmp_path)
    plan = build_batch_plan(graph, [date(2026, 1, 31), date(2026, 2, 28)])
    io = PresenceIO(set())
    report = apply_plan(plan, graph, project_root=tmp_path, execution=CTX, table_io=io, dry_run=True)
    replayed = replay_plan(plan, report, graph)
    assert not replayed.errors
    assert {f"{MONTHLY}@2026-01-31", f"{MONTHLY}@2026-02-28"} <= {e.task_id for e in replayed.entries}


FAILING_PROJECT = BATCH_PROJECT.replace(
    "        def build(self, ctx):\n            return Frame()",
    "        def build(self, ctx):\n"
    '            if ctx.period.key == "2026-02-28":\n'
    '                raise RuntimeError("synthetic failure")\n'
    "            return Frame()",
)


def failing_graph(root: Path) -> TaskGraph:
    return load_graph(write_project(root, FAILING_PROJECT))


def run_of(plan: Plan, period_controls_graph: TaskGraph, root: Path) -> RunReport:
    return apply_plan(plan, period_controls_graph, project_root=root, execution=CTX, table_io=PresenceIO(set()))


@pytest.mark.parametrize(
    ("period", "today", "field", "value"),
    [(date(2026, 2, 15), None, "period", "2026-02-15"), (None, date(2026, 3, 10), "today", "2026-03-10")],
)
def test_replay_of_a_period_plan_keeps_its_period(
    tmp_path: Path, period: date | None, today: date | None, field: str, value: str
) -> None:
    graph = failing_graph(tmp_path)
    plan = build_plan(graph, roots=[MONTHLY], period=period, today=today)
    report = run_of(plan, graph, tmp_path)
    assert report.ids("failed") == (MONTHLY,)
    replayed = replay_plan(plan, report, graph)
    assert getattr(replayed.selection, field) == value
    entry = replayed.entry(MONTHLY)
    assert entry.action == "run"
    assert entry.period is not None
    assert entry.period.key == "2026-02-28"


def test_replay_of_a_batch_plan_redoes_only_the_undone_periods(tmp_path: Path) -> None:
    graph = failing_graph(tmp_path)
    plan = build_batch_plan(graph, [date(2026, 1, 31), date(2026, 2, 28)])
    report = run_of(plan, graph, tmp_path)
    assert report.ids("failed") == (f"{MONTHLY}@2026-02-28",)
    replayed = replay_plan(plan, report, graph)
    assert replayed.selection.batch == ("2026-01-31", "2026-02-28")
    assert not replayed.errors
    assert actions(replayed) == {
        "main.sales.lookup": ("skip", "done in a previous run"),
        f"{MONTHLY}@2026-01-31": ("skip", "done in a previous run"),
        f"{MONTHLY}@2026-02-28": ("run", "selected"),
        "main.sales.summary": ("run", "selected"),
    }


def gaps_of(root: Path, capsys: pytest.CaptureFixture[str], *extra: str) -> list[dict[str, str]]:
    code = main(["run", "gaps", "--project", str(root), "--json", *extra])
    assert code == EXIT_OK
    return json.loads(capsys.readouterr().out)["gaps"]


def test_gaps_lists_exactly_the_missing_periods(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    root = write_project(tmp_path, BATCH_PROJECT)
    io = PresenceIO({(MONTHLY, "2026-02-28"), (MONTHLY, "2026-04-30")})
    monkeypatch.setattr("bricksmith.runner.service.default_table_io", lambda _context: io)
    found = gaps_of(root, capsys, "--period", "2026-01-01..2026-05-31")
    assert [(g["task_id"], g["period"]) for g in found] == [
        (MONTHLY, "2026-01-31"),
        (MONTHLY, "2026-03-31"),
        (MONTHLY, "2026-05-31"),
    ]
    assert {g["column"] for g in found} == {"closing"}
    assert not io.writes
    assert gaps_of(root, capsys, "--period", "2026-02-10..2026-02-20", "--task", "*.monthly_sales") == []


def test_gaps_ignores_periods_before_the_declared_start(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    root = write_project(tmp_path, PROJECT)
    io = PresenceIO(set())
    monkeypatch.setattr("bricksmith.runner.service.default_table_io", lambda _context: io)
    found = gaps_of(root, capsys, "--period", "2026-01-01..2026-05-31")
    assert [g["period"] for g in found] == ["2026-03-31", "2026-04-30", "2026-05-31"]


def test_gaps_prints_a_line_per_missing_period_or_says_none(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    root = write_project(tmp_path, OPEN_PROJECT)
    io = PresenceIO({(MONTHLY, "2026-01-31")})
    monkeypatch.setattr("bricksmith.runner.service.default_table_io", lambda _context: io)
    assert main(["run", "gaps", "--project", str(root), "--period", "2026-01-01..2026-02-28"]) == EXIT_OK
    assert capsys.readouterr().out.splitlines() == [f"{MONTHLY}  2026-02-28"]
    assert main(["run", "gaps", "--project", str(root), "--period", "2026-01-01..2026-01-31"]) == EXIT_OK
    assert capsys.readouterr().out.strip() == "no missing periods"


def test_gaps_needs_a_range_and_an_inspecting_backend(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = write_project(tmp_path, OPEN_PROJECT)
    assert main(["run", "gaps", "--project", str(root)]) == EXIT_USAGE
    monkeypatch.setattr("bricksmith.runner.service.default_table_io", lambda _context: InMemoryTableIO())
    assert main(["run", "gaps", "--project", str(root), "--period", "2026-01-01..2026-02-28"]) == EXIT_USAGE
