"""Segment reruns: period slices limited to selected values, filtered reads and the partial-period ledger."""

from __future__ import annotations

import json
import textwrap
from datetime import date
from typing import TYPE_CHECKING

import pytest

from bricksmith.cli.main import main
from bricksmith.context import ExecutionContext
from bricksmith.errors import EXIT_OK, EXIT_USAGE, EXIT_VALIDATION, ConfigError, ValidationError
from bricksmith.graph import load_graph
from bricksmith.plan import Plan, PlanEntry, ReadBinding, build_batch_plan, build_plan
from bricksmith.runner import InMemoryTableIO, apply_plan, run_entrypoint
from bricksmith.runner.context import TaskContext
from bricksmith.runner.partial import PartialLedger, PartialPeriod
from bricksmith.storage.plan import plan_write
from bricksmith.storage.spark import SparkTableIO
from bricksmith.storage.spec import parse_write_spec

if TYPE_CHECKING:
    from pathlib import Path

    from bricksmith.graph import TaskGraph

PROJECT = """
    from bricksmith.tasks import OverwriteTable, SliceTable


    class Stores(OverwriteTable):
        schema = {"store": "string", "region": "string"}

        def build(self, ctx):
            return []


    class DailyVisits(SliceTable):
        schema = {"day": "date", "region": "string", "channel": "string", "visits": "bigint"}
        partition_by = "day"
        period = "month_end"

        def build(self, ctx):
            return ctx.rows


    class MonthlyTotals(SliceTable):
        schema = {"month": "date", "visits": "bigint"}
        partition_by = "month"
        period = "month_end"
        reads = ("daily_visits",)

        def build(self, ctx):
            return []
"""
VISITS = "main.web.daily_visits"
TOTALS = "main.web.monthly_totals"
STORES = "main.web.stores"
APRIL = date(2026, 4, 15)


def write_project(root: Path, source: str = PROJECT) -> Path:
    path = root / "catalogs/main/web/tables.py"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(source), encoding="utf-8")
    return root


@pytest.fixture
def segment_rerun_graph(tmp_path: Path) -> TaskGraph:
    return load_graph(write_project(tmp_path))


def test_a_segment_rerun_limits_the_period_slice_to_the_selected_values(segment_rerun_graph: TaskGraph) -> None:
    plan = build_plan(segment_rerun_graph, roots=[VISITS], period=APRIL, segments={"region": ("north", "south")})
    assert not plan.errors
    entry = plan.entry(VISITS)
    assert entry.targets[0].options["partitions"] == [
        {"day": "2026-04-30", "region": "north"},
        {"day": "2026-04-30", "region": "south"},
    ]
    assert entry.segments == (("region", ("north", "south")),)
    assert plan.to_dict()["selection"]["segments"] == {"region": ["north", "south"]}  # pyright: ignore[reportIndexIssue]
    assert entry.to_dict()["segments"] == {"region": ["north", "south"]}


def test_several_dimensions_give_one_slice_per_combination(segment_rerun_graph: TaskGraph) -> None:
    segments = {"channel": ("web",), "region": ("north", "south")}
    options = (
        build_plan(segment_rerun_graph, roots=[VISITS], period=APRIL, segments=segments)
        .entry(VISITS)
        .targets[0]
        .options
    )
    assert options["partitions"] == [
        {"channel": "web", "day": "2026-04-30", "region": "north"},
        {"channel": "web", "day": "2026-04-30", "region": "south"},
    ]


def test_a_plan_without_segments_is_unchanged(segment_rerun_graph: TaskGraph) -> None:
    plan = build_plan(segment_rerun_graph, roots=[VISITS], period=APRIL)
    assert plan.entry(VISITS).targets[0].options["partitions"] == [{"day": "2026-04-30"}]
    assert "segments" not in plan.to_dict()["selection"]  # pyright: ignore[reportOperatorIssue]
    assert "segments" not in plan.entry(VISITS).to_dict()


def test_segments_change_the_fingerprint_and_round_trip(segment_rerun_graph: TaskGraph) -> None:
    whole = build_plan(segment_rerun_graph, roots=[VISITS], period=APRIL)
    part = build_plan(segment_rerun_graph, roots=[VISITS], period=APRIL, segments={"region": ("north",)})
    assert whole.fingerprint != part.fingerprint
    again = Plan.from_json(part.to_json())
    assert again.fingerprint == part.fingerprint
    assert again.selection.segments == (("region", ("north",)),)
    assert again.entry(VISITS).segments == (("region", ("north",)),)


def test_a_period_task_without_the_dimension_is_refused(segment_rerun_graph: TaskGraph) -> None:
    plan = build_plan(segment_rerun_graph, roots=[TOTALS], period=APRIL, segments={"region": ("north",)})
    codes = [i.code for i in plan.errors]
    assert codes == ["segment_column_missing"]
    assert TOTALS in plan.errors[0].message
    assert "region" in plan.errors[0].message


def test_a_segment_selection_without_a_period_task_is_refused(segment_rerun_graph: TaskGraph) -> None:
    plan = build_plan(segment_rerun_graph, roots=[STORES], segments={"region": ("north",)})
    assert [i.code for i in plan.errors] == ["segment_without_period_task"]


def test_a_task_without_a_period_runs_whole_in_a_segment_run(segment_rerun_graph: TaskGraph) -> None:
    plan = build_plan(segment_rerun_graph, roots=[STORES, VISITS], period=APRIL, segments={"region": ("north",)})
    assert not plan.errors
    assert plan.entry(STORES).segments == ()
    assert "partitions" not in plan.entry(STORES).targets[0].options


def test_a_batch_plan_keeps_the_segments_on_each_period(segment_rerun_graph: TaskGraph) -> None:
    plan = build_batch_plan(
        segment_rerun_graph, [date(2026, 3, 31), date(2026, 4, 30)], roots=[VISITS], segments={"region": ("north",)}
    )
    assert plan.selection.segments == (("region", ("north",)),)
    slices = [e.targets[0].options["partitions"] for e in plan.to_run]
    assert slices == [[{"day": "2026-03-31", "region": "north"}], [{"day": "2026-04-30", "region": "north"}]]


def test_replanning_keeps_the_segments(segment_rerun_graph: TaskGraph) -> None:
    from bricksmith.plan.build import plan_again  # noqa: PLC0415 - the function under test

    plan = build_plan(segment_rerun_graph, roots=[VISITS], period=APRIL, segments={"region": ("north",)})
    assert plan_again(plan, segment_rerun_graph).fingerprint == plan.fingerprint


def test_listed_partitions_may_name_columns_beyond_the_layout() -> None:
    options = {
        "write": "replace_partitions",
        "partition_by": "day",
        "partitions": [{"day": "2026-04-30", "region": "north"}, {"day": "2026-04-30", "region": "south"}],
    }
    spec = parse_write_spec(options)
    assert spec.partitions == (
        (("day", "2026-04-30"), ("region", "north")),
        (("day", "2026-04-30"), ("region", "south")),
    )
    plan = plan_write(
        "main.web.daily_visits",
        spec,
        operation="replace_partitions",
        input_columns=["day", "region"],
        target_columns=["day", "region"],
    )
    sql = " ".join(step.sql for step in plan.steps)
    assert "`region` = 'north'" in sql
    assert "`region` = 'south'" in sql


def test_listed_partitions_must_still_name_the_layout_columns() -> None:
    options = {"write": "replace_partitions", "partition_by": "day", "partitions": [{"region": "north"}]}
    with pytest.raises(ValidationError, match="every partition_by column"):
        parse_write_spec(options)


READS_PROJECT = """
    from bricksmith.tasks import OverwriteTable, SliceTable


    class Rows(list):
        dtypes = [("day", "date"), ("region", "string"), ("visits", "bigint")]


    class RawVisits(OverwriteTable):
        schema = {"day": "date", "region": "string", "visits": "bigint"}

        def build(self, ctx):
            return Rows()


    class RegionVisits(SliceTable):
        schema = {"day": "date", "region": "string", "visits": "bigint"}
        partition_by = "day"
        period = "month_end"
        reads = ("raw_visits",)

        def build(self, ctx):
            return Rows(ctx.read("raw_visits", segmented=True))
"""
RAW = "main.web.raw_visits"
REGION = "main.web.region_visits"
ROWS = [
    {"day": "2026-04-30", "region": "north", "visits": 3},
    {"day": "2026-04-30", "region": "south", "visits": 5},
    {"day": "2026-04-30", "region": "east", "visits": 7},
]
CTX = ExecutionContext(environment="test", parameters={})


def _entry(segments: tuple[tuple[str, tuple[str, ...]], ...] = ()) -> PlanEntry:
    binding = ReadBinding("raw_visits", "data", RAW)
    return PlanEntry("t", "run", "", "root", "table", "p.py", "T", reads=(binding,), segments=segments)


def test_a_segmented_read_keeps_only_the_selected_values() -> None:
    io = InMemoryTableIO({RAW: list(ROWS)})
    ctx = TaskContext(_entry((("region", ("north", "east")),)), CTX, io)
    assert ctx.segments == {"region": ("north", "east")}
    assert [r["region"] for r in ctx.read("raw_visits", segmented=True)] == ["north", "east"]  # pyright: ignore[reportUnknownVariableType, reportIndexIssue, reportGeneralTypeIssues]
    assert len(ctx.read("raw_visits")) == 3  # pyright: ignore[reportArgumentType]


def test_a_segmented_read_in_a_full_run_reads_every_row() -> None:
    ctx = TaskContext(_entry(), CTX, InMemoryTableIO({RAW: list(ROWS)}))
    assert ctx.segments == {}
    assert len(ctx.read("raw_visits", segmented=True)) == 3  # pyright: ignore[reportArgumentType]


def test_a_segmented_read_of_a_table_without_the_columns_is_refused() -> None:
    io = InMemoryTableIO({RAW: [{"day": "2026-04-30", "visits": 1}]})
    ctx = TaskContext(_entry((("region", ("north",)),)), CTX, io)
    with pytest.raises(ValidationError, match="segment columns region"):
        ctx.read("raw_visits", segmented=True)


def test_a_backend_without_segment_reads_is_refused() -> None:
    from bricksmith.runner.io import UnconfiguredTableIO  # noqa: PLC0415 - a backend without read_segment

    ctx = TaskContext(_entry((("region", ("north",)),)), CTX, UnconfiguredTableIO())
    with pytest.raises(ConfigError, match="cannot read by segment"):
        ctx.read("raw_visits", segmented=True)


class FakeFrame:
    def __init__(self, columns: list[str], filters: tuple[str, ...] = ()) -> None:
        self.columns = columns
        self.filters = filters

    def filter(self, condition: str) -> FakeFrame:
        return FakeFrame(self.columns, (*self.filters, condition))


class FakeSpark:
    sql = None

    def __init__(self) -> None:
        self.tables: list[str] = []

    def table(self, physical: str) -> FakeFrame:
        self.tables.append(physical)
        return FakeFrame(["day", "region", "visits"])


def test_the_spark_backend_filters_the_table_on_the_present_dimensions() -> None:
    spark = FakeSpark()
    frame = SparkTableIO(spark).read_segment(RAW, (("region", ("north", "o'neil")), ("channel", ("web",))))
    assert spark.tables == [RAW]
    assert isinstance(frame, FakeFrame)
    assert frame.filters == ("`region` IN ('north', 'o\\'neil')",)


def test_the_spark_backend_refuses_a_table_without_any_dimension() -> None:
    with pytest.raises(ValidationError, match="segment columns channel"):
        SparkTableIO(FakeSpark()).read_segment(RAW, (("channel", ("web",)),))


def test_a_segment_run_writes_only_the_selected_rows(tmp_path: Path) -> None:
    root = write_project(tmp_path, READS_PROJECT)
    graph = load_graph(root)
    plan = build_plan(
        graph, roots=[REGION], upstream=False, partial=True, period=APRIL, segments={"region": ("south",)}
    )
    assert not plan.errors
    io = InMemoryTableIO({RAW: list(ROWS)})
    report = apply_plan(plan, graph, project_root=root, execution=CTX, table_io=io)
    assert report.ok
    assert io.tables[REGION] == [{"day": "2026-04-30", "region": "south", "visits": 5}]


class PresenceIO(InMemoryTableIO):
    """In-memory I/O that also says which period slices hold rows."""

    def __init__(self, tables: dict[str, object], present: set[tuple[str, str]]) -> None:
        super().__init__(tables)
        self.present = present

    def has_rows(self, physical: str, column: str, key: str) -> bool:  # noqa: ARG002 - inspector interface
        return (physical, key) in self.present


ONLY_REGION = ["--task", REGION, "--no-upstream", "--partial", "--period", "2026-04-15"]


def ledger_of(root: Path) -> dict[str, dict[str, list[str]]]:
    return {key: dict(entry.segments) for key, entry in PartialLedger.of_project(root).read().items()}  # pyright: ignore[reportReturnType]


def test_run_plan_prints_the_segment_slices(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    root = write_project(tmp_path, READS_PROJECT)
    monkeypatch.setattr("bricksmith.runner.service.default_table_io", lambda _context: InMemoryTableIO())
    args = ["run", "plan", "--project", str(root), "--period", "2026-04-15", "--segment", "region=north,south"]
    assert main([*args, "--json"]) == EXIT_OK
    plan = json.loads(capsys.readouterr().out)
    assert plan["selection"]["segments"] == {"region": ["north", "south"]}
    entry = next(e for e in plan["entries"] if e["task_id"] == REGION)
    assert entry["targets"][0]["options"]["partitions"] == [
        {"day": "2026-04-30", "region": "north"},
        {"day": "2026-04-30", "region": "south"},
    ]


@pytest.mark.parametrize(
    ("extra", "code"),
    [(["--segment", "region"], EXIT_VALIDATION), (["--segment", "region=a", "--skip-present"], EXIT_USAGE)],
)
def test_run_plan_refuses_a_bad_or_conflicting_segment(tmp_path: Path, extra: list[str], code: int) -> None:
    root = write_project(tmp_path, READS_PROJECT)
    assert main(["run", "plan", "--project", str(root), "--period", "2026-04-15", *extra]) == code


def test_a_reviewed_plan_refuses_a_segment(tmp_path: Path) -> None:
    root = write_project(tmp_path, READS_PROJECT)
    path = tmp_path / "plan.json"
    path.write_text(build_plan(load_graph(root), period=APRIL).to_json(), encoding="utf-8")
    code = run_entrypoint(
        ["--project", str(root), "--plan", str(path), "--segment", "region=a"], table_io=InMemoryTableIO()
    )
    assert code == EXIT_USAGE


def test_segment_runs_record_a_partial_period_until_a_full_run(tmp_path: Path) -> None:
    root = write_project(tmp_path, READS_PROJECT)
    io = InMemoryTableIO({RAW: list(ROWS)})
    key = f"{REGION}@2026-04-30"
    assert run_entrypoint(["--project", str(root), *ONLY_REGION, "--segment", "region=north"], table_io=io) == EXIT_OK
    assert io.tables[REGION] == [ROWS[0]]
    assert ledger_of(root) == {key: {"region": ("north",)}}
    assert run_entrypoint(["--project", str(root), *ONLY_REGION, "--segment", "region=south"], table_io=io) == EXIT_OK
    assert ledger_of(root) == {key: {"region": ("north", "south")}}
    assert run_entrypoint(["--project", str(root), *ONLY_REGION], table_io=io) == EXIT_OK
    assert ledger_of(root) == {}


def test_a_staged_run_leaves_the_partial_ledger_untouched(tmp_path: Path) -> None:
    root = write_project(tmp_path, READS_PROJECT)
    io = InMemoryTableIO({RAW: list(ROWS)})
    key = f"{REGION}@2026-04-30"
    assert run_entrypoint(["--project", str(root), *ONLY_REGION, "--segment", "region=north"], table_io=io) == EXIT_OK
    before = ledger_of(root)
    assert before == {key: {"region": ("north",)}}
    assert run_entrypoint(["--project", str(root), *ONLY_REGION, "--stage"], table_io=io) == EXIT_OK
    assert ledger_of(root) == before


@pytest.mark.parametrize("command", [["run", "plan"], ["run", "apply"]])
def test_segment_does_not_combine_with_stage(tmp_path: Path, command: list[str]) -> None:
    root = write_project(tmp_path, READS_PROJECT)
    args = [*command, "--project", str(root), "--period", "2026-04-15", "--segment", "region=north", "--stage"]
    assert main(args) == EXIT_USAGE


def test_a_dry_run_records_nothing(tmp_path: Path) -> None:
    root = write_project(tmp_path, READS_PROJECT)
    io = InMemoryTableIO({RAW: list(ROWS)})
    args = ["--project", str(root), *ONLY_REGION, "--segment", "region=north", "--dry-run"]
    assert run_entrypoint(args, table_io=io) == EXIT_OK
    assert not PartialLedger.of_project(root).path.exists()


def test_a_full_run_without_a_partial_period_writes_no_ledger(tmp_path: Path) -> None:
    root = write_project(tmp_path, READS_PROJECT)
    assert run_entrypoint(["--project", str(root), *ONLY_REGION], table_io=InMemoryTableIO({RAW: list(ROWS)})) == 0
    assert not PartialLedger.of_project(root).path.exists()


def _record_partial(root: Path) -> None:
    entry = PartialPeriod(REGION, "2026-04-30", REGION, (("region", ("north",)),))
    PartialLedger.of_project(root).write({entry.key: entry})


def test_gaps_reports_a_partial_period(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    root = write_project(tmp_path, READS_PROJECT)
    _record_partial(root)
    io = PresenceIO({}, {(REGION, "2026-03-31"), (REGION, "2026-04-30")})
    monkeypatch.setattr("bricksmith.runner.service.default_table_io", lambda _context: io)
    window = ["--period", "2026-03-01..2026-04-30"]
    assert main(["run", "gaps", "--project", str(root), *window, "--json"]) == EXIT_OK
    out = json.loads(capsys.readouterr().out)
    assert out["gaps"] == []
    assert out["partial"] == [
        {"period": "2026-04-30", "physical": REGION, "segments": {"region": ["north"]}, "task_id": REGION}
    ]
    assert main(["run", "gaps", "--project", str(root), *window]) == EXIT_OK
    assert capsys.readouterr().out.splitlines()[-1] == f"{REGION}  2026-04-30  partial region=north"
    assert main(["run", "gaps", "--project", str(root), "--period", "2026-03-01..2026-03-31", "--json"]) == EXIT_OK
    assert json.loads(capsys.readouterr().out)["partial"] == []


def test_skip_present_plans_a_partial_period_again(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    root = write_project(tmp_path, READS_PROJECT)
    io = PresenceIO({}, {(REGION, "2026-03-31"), (REGION, "2026-04-30")})
    monkeypatch.setattr("bricksmith.runner.service.default_table_io", lambda _context: io)
    args = ["run", "plan", "--project", str(root), "--task", REGION, "--no-upstream", "--partial", "--skip-present"]

    def actions() -> dict[str, str]:
        assert main([*args, "--period", "2026-03-01..2026-04-30", "--json"]) == EXIT_OK
        return {p["selection"]["period"]: p["entries"][0]["action"] for p in json.loads(capsys.readouterr().out)}

    assert actions() == {"2026-03-31": "skip", "2026-04-30": "skip"}
    _record_partial(root)
    assert actions() == {"2026-03-31": "skip", "2026-04-30": "run"}
