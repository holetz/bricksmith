"""The input guard: a task runs only when its declared data inputs exist and hold rows for its period."""

from __future__ import annotations

import argparse
import textwrap
from dataclasses import dataclass, field
from datetime import date
from typing import TYPE_CHECKING

import pytest

from bricksmith.context import ExecutionContext
from bricksmith.errors import ValidationError
from bricksmith.graph import load_graph
from bricksmith.ops.events import MISSING_INPUT, PLATFORM
from bricksmith.ops.report import diagnose
from bricksmith.plan import build_plan
from bricksmith.runner import InMemoryTableIO, run_plan, service
from bricksmith.runner.inputs import InputState
from bricksmith.runner.inputs_spark import SparkInputInspector
from bricksmith.tasks import OverwriteTable

if TYPE_CHECKING:
    from pathlib import Path

    from bricksmith.plan import Plan

CTX = ExecutionContext(environment="test", parameters={})
DAY = "2026-11-28"
HAS_ROWS = InputState(exists=True, has_rows=True)
EMPTY = InputState(exists=True, has_rows=False)
GONE = InputState(exists=False)
TABLES = "main.sales"

PROJECT = """
    from bricksmith.tasks import OverwriteTable, SliceTable, Task


    class Frame:
        def __init__(self, columns):
            self.dtypes = columns


    class Source(Task):
        outputs = "src_rows"

        def run(self, ctx):
            ctx.write("src_rows", [1])


    class Daily(SliceTable):
        schema = {"id": "bigint", "day": "date"}
        cluster_by = ("day",)
        period = "day"
        period_column = "day"

        def build(self, ctx):
            return Frame([("id", "bigint"), ("day", "date")])


    class Consumer(Task):
        outputs = "consumer_out"
        reads = ("daily", "src_rows")

        def run(self, ctx):
            ctx.write("consumer_out", [ctx.read("daily"), ctx.read("src_rows")])


    class Downstream(Task):
        outputs = "downstream_out"
        reads = "consumer_out"

        def run(self, ctx):
            ctx.write("downstream_out", ctx.read("consumer_out"))

    %s
"""

TABLE_CONSUMER = """
    class Lenient(OverwriteTable):
        schema = {"id": "bigint"}
        reads = ("daily", "src_rows")
        %s

        def build(self, ctx):
            return Frame([("id", "bigint")])
"""


@dataclass
class FakeInspector:
    """Answers from a dictionary; unknown tables do not exist. Records every call."""

    states: dict[str, InputState] = field(default_factory=dict)
    failing: frozenset[str] = frozenset()
    calls: list[tuple[str, str | None, str | None]] = field(default_factory=list)

    def inspect(self, physical: str, *, column: str | None = None, value: str | None = None) -> InputState:
        self.calls.append((physical, column, value))
        if physical in self.failing:
            msg = "metadata unavailable"
            raise ConnectionError(msg)
        return self.states.get(physical, GONE)


def name(output: str) -> str:
    return f"{TABLES}.{output}"


def healthy() -> dict[str, InputState]:
    return {name(t): HAS_ROWS for t in ("daily", "src_rows", "consumer_out")}


def project(root: Path, extra: str = "") -> Plan:
    body = textwrap.dedent(PROJECT) % textwrap.dedent(extra)
    path = root / "catalogs" / "main" / "sales" / "tasks.py"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    graph = load_graph(root, context=CTX)
    return build_plan(graph, period=date.fromisoformat(DAY), done=(name("daily"), name("source")))


def run(root: Path, plan: Plan, inspector: FakeInspector | None, io: InMemoryTableIO | None = None):  # noqa: ANN201
    return run_plan(plan, project_root=root, execution=CTX, table_io=io or InMemoryTableIO(), input_inspector=inspector)


def states(report) -> dict[str, str]:  # noqa: ANN001
    return {r.task_id.removeprefix(f"{TABLES}."): r.state for r in report.results}


def test_healthy_inputs_let_the_task_run(tmp_path: Path) -> None:
    plan = project(tmp_path)
    io = InMemoryTableIO({name("daily"): "d", name("src_rows"): "s"})
    report = run(tmp_path, plan, FakeInspector(healthy()), io)
    assert states(report)["consumer"] == "succeeded"
    assert states(report)["downstream"] == "succeeded"


def test_a_missing_table_blocks_the_task_and_its_dependents_without_writing(tmp_path: Path) -> None:
    plan = project(tmp_path)
    inspector = FakeInspector({name("daily"): HAS_ROWS})
    io = InMemoryTableIO({name("daily"): "d"})
    report = run(tmp_path, plan, inspector, io)
    found = {r.task_id: r for r in report.results}
    consumer = found[name("consumer")]
    assert states(report)["consumer"] == "blocked"
    assert states(report)["downstream"] == "blocked"
    assert f"{name('src_rows')}: the table does not exist" in consumer.reason
    assert consumer.error is not None
    assert consumer.error["class"] == MISSING_INPUT
    assert consumer.attempts == 0
    assert not consumer.writes
    assert consumer.blocked_by == ()
    assert found[name("downstream")].blocked_by == (name("consumer"),)
    assert io.writes == []
    assert not report.ok


def test_an_empty_period_slice_blocks_and_the_probe_asks_for_that_slice(tmp_path: Path) -> None:
    plan = project(tmp_path)
    inspector = FakeInspector({**healthy(), name("daily"): EMPTY})
    report = run(tmp_path, plan, inspector)
    consumer = next(r for r in report.results if r.task_id == name("consumer"))
    assert consumer.state == "blocked"
    assert f"{name('daily')}: no rows for day = {DAY}" in consumer.reason
    assert (name("daily"), "day", DAY) in inspector.calls
    assert (name("src_rows"), None, None) in inspector.calls


def test_an_empty_input_without_a_period_blocks(tmp_path: Path) -> None:
    plan = project(tmp_path)
    inspector = FakeInspector({**healthy(), name("src_rows"): EMPTY})
    consumer = next(r for r in run(tmp_path, plan, inspector).results if r.task_id == name("consumer"))
    assert consumer.state == "blocked"
    assert consumer.reason.endswith(f"{name('src_rows')}: no rows")


def test_every_problem_is_listed_and_each_input_is_inspected_once(tmp_path: Path) -> None:
    plan = project(tmp_path)
    inspector = FakeInspector()
    consumer = next(r for r in run(tmp_path, plan, inspector).results if r.task_id == name("consumer"))
    assert name("daily") in consumer.reason
    assert name("src_rows") in consumer.reason
    assert sorted(c[0] for c in inspector.calls) == [name("daily"), name("src_rows")]


def test_an_inspector_error_blocks_with_the_platform_class(tmp_path: Path) -> None:
    plan = project(tmp_path)
    inspector = FakeInspector(healthy(), failing=frozenset({name("src_rows")}))
    consumer = next(r for r in run(tmp_path, plan, inspector).results if r.task_id == name("consumer"))
    assert consumer.state == "blocked"
    assert consumer.error is not None
    assert consumer.error["class"] == PLATFORM
    assert "could not be inspected (ConnectionError)" in consumer.reason


def test_without_an_inspector_nothing_is_checked(tmp_path: Path) -> None:
    plan = project(tmp_path)
    io = InMemoryTableIO({name("daily"): "d", name("src_rows"): "s"})
    assert states(run(tmp_path, plan, None, io))["consumer"] == "succeeded"


def test_a_dry_run_inspects_nothing(tmp_path: Path) -> None:
    plan = project(tmp_path)
    inspector = FakeInspector()
    report = run_plan(
        plan, project_root=tmp_path, execution=CTX, table_io=InMemoryTableIO(), dry_run=True, input_inspector=inspector
    )
    assert report.dry_run
    assert inspector.calls == []


def test_a_table_opts_out_as_a_whole(tmp_path: Path) -> None:
    plan = project(tmp_path, TABLE_CONSUMER % "require_inputs = False")
    inspector = FakeInspector()
    report = run(tmp_path, plan, inspector, InMemoryTableIO({name("daily"): "d", name("src_rows"): "s"}))
    assert states(report)["lenient"] == "succeeded"
    assert states(report)["consumer"] == "blocked"


def test_a_table_opts_out_of_single_inputs_by_name_or_physical_table(tmp_path: Path) -> None:
    plan = project(tmp_path, TABLE_CONSUMER % f'optional_inputs = ("src_rows", "{name("daily")}")')
    inspector = FakeInspector()
    run(tmp_path, plan, inspector, InMemoryTableIO({name("daily"): "d", name("src_rows"): "s"}))
    assert [c for c in inspector.calls if c[0] in (name("daily"), name("src_rows"))] == [
        (name("daily"), "day", DAY),
        (name("src_rows"), None, None),
    ]  # only the consumer task inspects; the lenient table asked for nothing
    assert len(inspector.calls) == 2


def test_the_opt_out_attributes_are_validated() -> None:
    with pytest.raises(ValidationError, match="require_inputs must be True or False"):

        class _NotABool(OverwriteTable):
            schema = {"id": "bigint"}  # noqa: RUF012 - declaration literal
            require_inputs = "no"  # type: ignore[assignment]

    with pytest.raises(ValidationError, match="optional_inputs must be a name or a list of names"):

        class _NotNames(OverwriteTable):
            schema = {"id": "bigint"}  # noqa: RUF012 - declaration literal
            optional_inputs = (1,)  # type: ignore[assignment]


def test_the_diagnosis_names_the_missing_input(tmp_path: Path) -> None:
    plan = project(tmp_path)
    report = run(tmp_path, plan, FakeInspector({name("daily"): HAS_ROWS}))
    diagnosis = diagnose(report, name("consumer"), plan)
    assert diagnosis.error_class == MISSING_INPUT
    assert name("src_rows") in diagnosis.cause
    assert diagnosis.root_causes == (name("consumer"),)


class FakeSpark:
    """A recording session: ``tables`` are the existing ones, ``rows`` the ones that hold a row."""

    def __init__(self, tables: set[str], rows: set[str]) -> None:
        self.tables, self.rows, self.queries = tables, rows, []
        self.catalog = self

    def tableExists(self, physical: str) -> bool:  # noqa: N802 - Spark API
        return physical in self.tables

    def sql(self, query: str) -> FakeSpark:
        self.queries.append(query)
        self._table = query.partition("FROM ")[2].split(" ")[0].replace("`", "")
        return self

    def take(self, _count: int) -> list[int]:
        return [1] if self._table in self.rows else []


def test_the_spark_inspector_probes_existence_then_one_row(tmp_path: Path) -> None:  # noqa: ARG001
    spark = FakeSpark({"c.s.t", "c.s.empty"}, {"c.s.t"})
    inspector = SparkInputInspector(spark)
    assert inspector.inspect("c.s.gone") == GONE
    assert inspector.inspect("c.s.empty") == EMPTY
    assert inspector.inspect("c.s.t", column="day", value=DAY) == HAS_ROWS
    assert spark.queries[-1] == "SELECT 1 FROM `c`.`s`.`t` WHERE `day` = DATE '2026-11-28' LIMIT 1"
    assert spark.queries[0] == "SELECT 1 FROM `c`.`s`.`empty` LIMIT 1"


def test_the_spark_inspector_never_interpolates_a_non_date_value() -> None:
    spark = FakeSpark({"c.s.t"}, {"c.s.t"})
    SparkInputInspector(spark).inspect("c.s.t", column="day", value="x' OR 1=1 --")
    assert spark.queries == ["SELECT 1 FROM `c`.`s`.`t` LIMIT 1"]


def test_the_spark_inspector_creates_the_session_on_first_use() -> None:
    made: list[FakeSpark] = []

    def factory() -> FakeSpark:
        made.append(FakeSpark({"c.s.t"}, {"c.s.t"}))
        return made[0]

    inspector = SparkInputInspector(factory)
    assert made == []
    assert inspector.inspect("c.s.t").has_rows
    assert inspector.inspect("c.s.t").has_rows
    assert len(made) == 1


class _Report:
    ok = True
    results = ()

    def to_dict(self) -> dict[str, object]:
        return {"counts": {}}


class _Plan:
    def authorize(self, *_: object) -> _Plan:
        return self


def _apply(monkeypatch: pytest.MonkeyPatch, argv: list[str], table_io: object | None = None) -> dict[str, object]:
    seen: dict[str, object] = {}

    def fake_apply(*_: object, **options: object) -> _Report:
        seen.update(options)
        return _Report()

    monkeypatch.setattr(service, "apply_plan", fake_apply)
    monkeypatch.setattr(service, "context_from_args", lambda _: object())

    def fake_io(_: object, *, project_root: object = None) -> object:
        seen["project_root"] = project_root
        return object()

    monkeypatch.setattr(service, "default_table_io", fake_io)
    parser = argparse.ArgumentParser()
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--project", default=".")
    service.add_run_options(parser)
    code = service.apply_from_args(parser.parse_args(argv), plan=_Plan(), graph=object(), table_io=table_io)  # type: ignore[arg-type]
    assert code == 0
    return seen


def test_the_run_commands_guard_inputs_with_the_spark_inspector_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    assert isinstance(_apply(monkeypatch, [])["input_inspector"], SparkInputInspector)


def test_no_input_check_turns_the_guard_off_for_the_run(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _apply(monkeypatch, ["--no-input-check"])["input_inspector"] is None


def test_the_default_backend_gets_the_project_root_for_its_registry(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _apply(monkeypatch, ["--project", "proj"])["project_root"] == "proj"


def test_an_injected_table_backend_is_not_inspected_through_spark(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _apply(monkeypatch, [], table_io=InMemoryTableIO())["input_inspector"] is None
