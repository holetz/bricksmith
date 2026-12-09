"""run validate-plan: build each table's plan, compare its schema with the declared and live ones, write nothing."""

from __future__ import annotations

import json
import textwrap
from typing import TYPE_CHECKING

import pytest

from bricksmith.cli.main import main
from bricksmith.context import ExecutionContext
from bricksmith.errors import EXIT_OK, EXIT_VALIDATION, ValidationError
from bricksmith.graph import load_graph
from bricksmith.plan import build_plan
from bricksmith.runner import InMemoryTableIO, service
from bricksmith.runner import cli as run_cli
from bricksmith.runner import io as runner_io
from bricksmith.runner.validate import (
    FAILED,
    MISMATCH,
    OK,
    SKIPPED,
    SLOW,
    ReadOnlyTableIO,
    SchemaCheck,
    reader_for,
    validate_plan_schemas,
)
from bricksmith.tasks.tables import check_frame

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

CTX = ExecutionContext(environment="test", parameters={})
PROJECT = """
    import threading

    from bricksmith.tasks import OverwriteTable, Scd2Table, Task


    class Frame:
        def __init__(self, dtypes):
            self.dtypes = dtypes


    class Matching(OverwriteTable):
        schema = {"id": "bigint", "amount": "decimal(10,2)"}

        def build(self, ctx):
            ctx.read_external("raw.events")
            return Frame([("id", "bigint"), ("amount", "decimal(10,2)")])


    class Drifted(OverwriteTable):
        schema = {"id": "bigint", "label": "string"}

        def build(self, ctx):
            return Frame([("id", "int"), ("note", "string")])


    class Writer(OverwriteTable):
        schema = {"id": "bigint"}

        def build(self, ctx):
            ctx.write("writer", Frame([("id", "bigint")]))
            return Frame([("id", "bigint")])


    class Busy(OverwriteTable):
        schema = {"id": "bigint"}

        def build(self, ctx):
            threading.Event().wait(2)
            return Frame([("id", "bigint")])


    class Broken(OverwriteTable):
        schema = {"id": "bigint"}

        def build(self, ctx):
            raise RuntimeError("no such column")


    class NotAFrame(OverwriteTable):
        schema = {"id": "bigint"}

        def build(self, ctx):
            return 42


    class History(Scd2Table):
        schema = {"id": "bigint", "status": "string", "day": "date"}
        keys = "id"
        tracked = ("status",)
        effective = "day"

        def build(self, ctx):
            return Frame([("id", "bigint"), ("status", "string"), ("day", "date")])


    class Notify(Task):
        outputs = "notify"
        operations = ("overwrite",)

        def run(self, ctx):
            ctx.write("notify", 1)
"""


def name(task: str) -> str:
    return f"main.sales.{task}"


@pytest.fixture
def validate_plan_root(tmp_path: Path) -> Path:
    path = tmp_path / "catalogs/main/sales/tables.py"
    path.parent.mkdir(parents=True)
    path.write_text(textwrap.dedent(PROJECT), encoding="utf-8")
    return tmp_path


class DictReader:
    def __init__(self, tables: Mapping[str, Mapping[str, str]]) -> None:
        self.tables = tables
        self.asked: list[str] = []

    def columns(self, physical: str) -> Mapping[str, str] | None:
        self.asked.append(physical)
        return self.tables.get(physical)


def validate(
    validate_plan_root: Path,
    *tasks: str,
    reader: DictReader | None = None,
    io: InMemoryTableIO | None = None,
    timeout: float = 5,
) -> dict[str, SchemaCheck]:
    graph = load_graph(validate_plan_root, context=CTX)
    plan = build_plan(graph, roots=[name(t) for t in tasks])
    backend = io or InMemoryTableIO({"raw.events": object()})
    found = validate_plan_schemas(plan, validate_plan_root, CTX, backend, reader=reader, timeout=timeout)
    return {check.task_id.rsplit(".", 1)[-1]: check for check in found}


def test_a_matching_plan_is_ok_against_the_declared_schema_and_the_live_table(validate_plan_root: Path) -> None:
    reader = DictReader({name("matching"): {"id": "bigint", "amount": "decimal(10,2)"}})
    io = InMemoryTableIO({"raw.events": object()})
    check = validate(validate_plan_root, "matching", reader=reader, io=io)["matching"]
    assert (check.state, check.declared, check.live, check.live_exists) == (OK, (), (), True)
    assert check.columns == {"id": "bigint", "amount": "decimal(10,2)"}
    assert io.reads == ["raw.events"]
    assert io.writes == []


def test_missing_wrong_and_extra_columns_use_the_wording_the_write_check_raises(validate_plan_root: Path) -> None:
    check = validate(validate_plan_root, "drifted")["drifted"]
    assert check.state == MISMATCH
    assert check.declared == ("missing: label", "wrong type: id (declared bigint, built int)", "extra: note")
    assert check.live_exists is None
    with pytest.raises(ValidationError, match="missing: label; wrong type: id"):
        check_frame("drifted", {"id": "bigint", "label": "string"}, type("F", (), {"dtypes": [("id", "int")]})())


def test_a_live_table_that_differs_from_the_built_frame_is_reported(validate_plan_root: Path) -> None:
    reader = DictReader({name("matching"): {"id": "int", "amount": "decimal(10,2)", "old": "string"}})
    check = validate(validate_plan_root, "matching", reader=reader)["matching"]
    assert check.state == MISMATCH
    assert check.declared == ()
    assert check.live == ("missing: old", "wrong type: id (live int, built bigint)")
    assert "the live table" in check.reason


def test_an_absent_live_table_is_noted_and_not_a_failure(validate_plan_root: Path) -> None:
    check = validate(validate_plan_root, "matching", reader=DictReader({}))["matching"]
    assert (check.state, check.live_exists) == (OK, False)


def test_the_strategy_generated_columns_of_the_live_table_are_ignored(validate_plan_root: Path) -> None:
    live = {"id": "bigint", "status": "string", "day": "date", "valid_from": "date", "valid_to": "date"}
    reader = DictReader({name("history"): {**live, "is_current": "boolean"}})
    check = validate(validate_plan_root, "history", reader=reader)["history"]
    assert (check.state, check.live) == (OK, ())


def test_a_build_that_outlasts_the_timeout_is_flagged_as_real_work(validate_plan_root: Path) -> None:
    check = validate(validate_plan_root, "busy", timeout=0.05)["busy"]
    assert check.state == SLOW
    assert "real work while planning" in check.reason
    assert not check.ok


def test_a_write_during_the_build_is_refused_and_nothing_is_written(validate_plan_root: Path) -> None:
    io = InMemoryTableIO()
    check = validate(validate_plan_root, "writer", io=io)["writer"]
    assert check.state == FAILED
    assert check.error is not None
    assert "validate-plan writes nothing" in check.error["message"]
    assert io.writes == []


def test_a_raising_build_a_non_frame_and_a_plain_task_are_reported(validate_plan_root: Path) -> None:
    found = validate(validate_plan_root, "broken", "not_a_frame", "notify")
    assert found["broken"].state == FAILED
    assert found["broken"].error == {"type": "RuntimeError", "message": "no such column"}
    assert (found["not_a_frame"].state, found["not_a_frame"].reason) == (
        FAILED,
        "build must return a DataFrame with dtypes, got int",
    )
    assert found["notify"].state == SKIPPED
    assert found["notify"].ok


def test_an_import_failure_is_reported_for_the_task(validate_plan_root: Path) -> None:
    graph = load_graph(validate_plan_root, context=CTX)
    plan = build_plan(graph, roots=[name("matching")])

    def broken_loader(*_: object) -> type:
        msg = "syntax error"
        raise SyntaxError(msg)

    (check,) = validate_plan_schemas(plan, validate_plan_root, CTX, InMemoryTableIO(), loader=broken_loader)
    assert (check.state, check.reason) == (FAILED, "import failed")


def test_only_the_roots_are_validated_and_the_timeout_must_be_positive(validate_plan_root: Path) -> None:
    graph = load_graph(validate_plan_root, context=CTX)
    plan = build_plan(graph)
    assert {
        c.task_id for c in validate_plan_schemas(plan, validate_plan_root, CTX, InMemoryTableIO(), timeout=0.05)
    } == {e.task_id for e in plan.to_run}
    with pytest.raises(ValidationError, match="timeout must be positive"):
        validate_plan_schemas(plan, validate_plan_root, CTX, InMemoryTableIO(), timeout=0)


def test_the_read_only_backend_passes_reads_and_refuses_writes() -> None:
    inner = InMemoryTableIO({"t": 1})
    io = ReadOnlyTableIO(inner)
    assert io.read("t") == 1
    with pytest.raises(ValidationError, match="tried to merge 't'"):
        io.write("t", 2, operation="merge")
    assert inner.writes == []


def test_a_backend_without_spark_gets_no_live_reader() -> None:
    assert reader_for(InMemoryTableIO()) is None

    class Session:
        class catalog:  # noqa: N801 - mirrors the Spark attribute
            @staticmethod
            def tableExists(physical: str) -> bool:  # noqa: N802 - mirrors the Spark method
                return physical == "a.b.c"

        @staticmethod
        def table(physical: str) -> object:
            assert physical == "a.b.c"
            return type("Frame", (), {"dtypes": [("id", "bigint")]})()

    class SparkIO(InMemoryTableIO):
        spark = Session()

    reader = reader_for(SparkIO())
    assert reader is not None
    assert reader.columns("a.b.c") == {"id": "bigint"}
    assert reader.columns("a.b.d") is None


def cli(monkeypatch: pytest.MonkeyPatch, validate_plan_root: Path, *argv: str) -> int:
    monkeypatch.setattr(service, "context_from_args", lambda _: CTX)
    monkeypatch.setattr(run_cli, "context_from_args", lambda _: CTX)
    monkeypatch.setattr(runner_io, "default_table_io", lambda *_, **__: InMemoryTableIO({"raw.events": object()}))
    return main(["run", "validate-plan", "--project", str(validate_plan_root), *argv])


def test_the_command_exits_zero_when_every_task_matches(
    validate_plan_root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert (
        cli(monkeypatch, validate_plan_root, "--task", name("matching"), "--task", name("notify"), "--json") == EXIT_OK
    )
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert [t["state"] for t in payload["tasks"]] == [OK, SKIPPED]


def test_the_command_lists_the_problems_and_exits_with_validation(
    validate_plan_root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli(monkeypatch, validate_plan_root, "--task", name("drifted"), "--task", name("broken")) == EXIT_VALIDATION
    out = capsys.readouterr().out
    assert "mismatch main.sales.drifted  the built schema differs from the declared schema" in out
    assert "declared wrong type: id (declared bigint, built int)" in out
    assert "RuntimeError: no such column" in out


def test_the_command_refuses_a_plan_with_errors(
    validate_plan_root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli(monkeypatch, validate_plan_root, "--task", "main.sales.unknown") == EXIT_VALIDATION
    assert "error[" in capsys.readouterr().out
