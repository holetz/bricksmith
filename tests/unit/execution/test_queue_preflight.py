"""The queue preflight: declared output schemas against existing tables and external connections, metadata only."""

from __future__ import annotations

import textwrap
from typing import TYPE_CHECKING

import pytest

from bricksmith.context import ExecutionContext
from bricksmith.errors import ValidationError
from bricksmith.graph import load_graph
from bricksmith.plan import build_plan
from bricksmith.runner.queue_preflight import (
    CONNECTION,
    SCHEMA,
    Access,
    PreflightFinding,
    QueuePreflight,
    QueuePreflightError,
    preflight_plan,
)
from bricksmith.runner.validate import SparkSchemaReader
from bricksmith.tasks.tables import schema_problems

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

    from bricksmith.plan import Plan

CTX = ExecutionContext(environment="test", parameters={})
PROJECT = """
    from bricksmith.tasks import OverwriteTable, Scd2Table, Task


    class Orders(OverwriteTable):
        schema = {"id": "bigint", "amount": "decimal(10,2)"}

        def build(self, ctx):
            ctx.read_external("fed.raw.orders")
            raise AssertionError("the preflight never builds")


    class Clients(OverwriteTable):
        schema = {"id": "bigint", "name": "string"}

        def build(self, ctx):
            ctx.read_external("fed.raw.clients")
            ctx.read_external("files.drop")
            raise AssertionError("the preflight never builds")


    class History(Scd2Table):
        schema = {"id": "bigint", "status": "string", "day": "date"}
        keys = "id"
        tracked = ("status",)
        effective = "day"

        def build(self, ctx):
            raise AssertionError("the preflight never builds")


    class Notify(Task):
        outputs = "notify"
        operations = ("overwrite",)

        def run(self, ctx):
            raise AssertionError("the preflight never runs a task")
"""


def name(task: str) -> str:
    return f"main.sales.{task}"


@pytest.fixture
def queue_preflight_plan(tmp_path: Path) -> Plan:
    path = tmp_path / "catalogs/main/sales/tables.py"
    path.parent.mkdir(parents=True)
    path.write_text(textwrap.dedent(PROJECT), encoding="utf-8")
    built = build_plan(load_graph(tmp_path, context=CTX))
    assert not built.errors
    return built


class Columns:
    """A live schema reader over fixed metadata; records what it was asked."""

    def __init__(self, tables: Mapping[str, Mapping[str, str]]) -> None:
        self.tables = tables
        self.asked: list[str] = []

    def columns(self, physical: str) -> Mapping[str, str] | None:
        self.asked.append(physical)
        return self.tables.get(physical)


class Connections:
    """Foreign catalog ``fed`` goes through connection ``crm``; ``files.*`` uses none."""

    def __init__(self, *, allowed: bool) -> None:
        self.allowed = allowed
        self.checked: list[str] = []

    def connection_for(self, physical: str) -> str | None:
        return "crm" if physical.startswith("fed.") else None

    def check(self, connection: str) -> Access:
        self.checked.append(connection)
        return Access(self.allowed, "runner@example.test", "" if self.allowed else "no USE_CONNECTION")


MATCHING = {
    name("orders"): {"id": "bigint", "amount": "decimal(10,2)"},
    name("clients"): {"id": "bigint", "name": "string"},
    name("history"): {
        "id": "bigint",
        "status": "string",
        "day": "date",
        "valid_from": "timestamp",
        "valid_to": "timestamp",
        "is_current": "boolean",
    },
}


def test_a_plan_without_divergence_passes(queue_preflight_plan: Plan) -> None:
    reader = Columns(MATCHING)
    access = Connections(allowed=True)
    report = preflight_plan(queue_preflight_plan, reader=reader, access=access)
    assert report.ok
    assert report.findings == ()
    assert report.not_checked == ()
    assert report.lines() == ["ok"]
    assert sorted(reader.asked) == sorted(MATCHING)  # a task with no declared schema is not compared
    assert access.checked == ["crm"]  # each connection once; a read with no connection is not checked


def test_a_missing_table_passes(queue_preflight_plan: Plan) -> None:
    assert preflight_plan(queue_preflight_plan, reader=Columns({})).findings == ()


def test_a_divergent_schema_names_task_table_and_column(queue_preflight_plan: Plan) -> None:
    live = {**MATCHING, name("orders"): {"id": "int", "amount": "decimal(10,2)", "note": "string"}}
    report = preflight_plan(queue_preflight_plan, reader=Columns(live))
    assert not report.ok
    assert report.findings == (
        PreflightFinding(name("orders"), SCHEMA, name("orders"), "wrong type: id (declared bigint, table int)"),
        PreflightFinding(name("orders"), SCHEMA, name("orders"), "extra: note"),
    )


def test_a_declared_column_missing_from_the_table_is_a_finding(queue_preflight_plan: Plan) -> None:
    live = {**MATCHING, name("clients"): {"id": "bigint"}}
    (finding,) = preflight_plan(queue_preflight_plan, reader=Columns(live)).findings
    assert (finding.task_id, finding.cause) == (name("clients"), "missing: name")


def test_generated_columns_are_not_extra_but_other_columns_are(queue_preflight_plan: Plan) -> None:
    history = {**MATCHING[name("history")], "audit": "string"}
    (finding,) = preflight_plan(queue_preflight_plan, reader=Columns({**MATCHING, name("history"): history})).findings
    assert finding.cause == "extra: audit"


def test_skipped_entries_are_not_checked(tmp_path: Path, queue_preflight_plan: Plan) -> None:
    resumed = build_plan(load_graph(tmp_path, context=CTX), done=(name("clients"),))
    assert {e.task_id for e in resumed.entries if e.action == "skip"} == {name("clients")}
    reader = Columns({name("clients"): {"other": "string"}})
    access = Connections(allowed=False)
    report = preflight_plan(resumed, reader=reader, access=access)
    assert [f.task_id for f in report.findings] == [name("orders")]
    assert name("clients") not in reader.asked
    assert queue_preflight_plan.fingerprint != resumed.fingerprint


def test_a_denied_connection_names_identity_connection_and_task(queue_preflight_plan: Plan) -> None:
    access = Connections(allowed=False)
    report = preflight_plan(queue_preflight_plan, reader=Columns(MATCHING), access=access)
    assert [(f.task_id, f.kind, f.subject) for f in report.findings] == [
        (name("clients"), CONNECTION, "crm"),
        (name("orders"), CONNECTION, "crm"),
    ]
    assert "runner@example.test cannot use connection crm (read fed.raw.clients): no USE_CONNECTION" in (
        report.findings[0].cause
    )
    assert access.checked == ["crm"]


def test_a_side_without_a_reader_is_not_checked_never_passed(queue_preflight_plan: Plan) -> None:
    report = preflight_plan(queue_preflight_plan)
    assert report.ok
    assert report.not_checked == (SCHEMA, CONNECTION)
    assert report.lines() == [
        "not-checked  schema: no live schema reader was given",
        "not-checked  connection: no connection access was given",
    ]
    assert report.to_dict() == {"ok": True, "findings": [], "not_checked": ["schema", "connection"]}


def test_require_raises_with_every_finding(queue_preflight_plan: Plan) -> None:
    live = {**MATCHING, name("orders"): {"id": "bigint"}}
    preflight = QueuePreflight(reader=Columns(live), access=Connections(allowed=False))
    with pytest.raises(QueuePreflightError) as caught:
        preflight.require(queue_preflight_plan)
    assert isinstance(caught.value, ValidationError)
    assert len(caught.value.report.findings) == 3
    assert "missing: amount" in str(caught.value)
    assert "cannot use connection crm" in str(caught.value)
    assert QueuePreflight(reader=Columns(MATCHING), access=Connections(allowed=True)).require(queue_preflight_plan).ok


class MetadataOnlyFrame:
    """A DataFrame double: its schema is metadata, any data access fails the test."""

    def __init__(self, dtypes: list[tuple[str, str]]) -> None:
        self.dtypes = dtypes

    def __getattr__(self, item: str) -> object:
        msg = f"the preflight read data: DataFrame.{item}"
        raise AssertionError(msg)


class MetadataOnlySpark:
    def __init__(self, tables: Mapping[str, Mapping[str, str]]) -> None:
        self.tables = tables
        self.catalog = self

    def tableExists(self, physical: str) -> bool:  # noqa: N802 - the Spark catalog API
        return physical in self.tables

    def table(self, physical: str) -> MetadataOnlyFrame:
        return MetadataOnlyFrame(list(self.tables[physical].items()))

    def sql(self, statement: str) -> object:
        msg = f"the preflight ran a statement: {statement}"
        raise AssertionError(msg)


def test_the_spark_reader_reads_metadata_only(queue_preflight_plan: Plan) -> None:
    live = {**MATCHING, name("clients"): {"id": "bigint", "name": "int"}}
    spark = MetadataOnlySpark(live)
    report = preflight_plan(queue_preflight_plan, reader=SparkSchemaReader(lambda: spark))
    assert [f.cause for f in report.findings] == ["wrong type: name (declared string, table int)"]


def test_schema_problems_keeps_its_default_wording() -> None:
    assert schema_problems({"id": "bigint"}, {"id": "int"}) == ["wrong type: id (declared bigint, built int)"]
