"""Column rename plan: map parsing and the per-table ordered plan (Spark-free, synthetic schemas)."""

from __future__ import annotations

import dataclasses
import json
import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.evolution.column_rename import (
    DONE,
    FK_ADD,
    FK_DROP,
    PENDING,
    REFUSED,
    ColumnRenameBlockedError,
    ColumnRenameSpecError,
    ColumnRenameVerificationError,
    RenameJournal,
    apply_column_renames,
    apply_refusals,
    final_paths,
    load_column_rename_map,
    parse_column_rename_map,
    plan_column_renames,
    plan_live,
    rehearse,
)
from bricksmith.evolution.diff import renamed_live
from bricksmith.evolution.model import TableSchema
from bricksmith.evolution.relocate import running_dependents

if TYPE_CHECKING:
    from pathlib import Path

ORDERS = "c.s.orders"
LINES = "c.s.lines"
MAPPED = {"delta.columnMapping.mode": "name"}


def orders(**extra: Any) -> TableSchema:  # noqa: ANN401
    data: dict[str, Any] = {
        "columns": [
            {"name": "order_id", "type": "bigint"},
            {"name": "cust_no", "type": "bigint"},
            {
                "name": "addr",
                "type": {"struct": [{"name": "zip", "type": "string"}, {"name": "city", "type": "string"}]},
            },
        ],
        "checks": {"positive_cust": "cust_no > 0", "zip_len": "length(addr.zip) = 5", "other": "order_id > 0"},
        "primary_key": ["order_id", "cust_no"],
        "key_name": "pk_orders",
        **extra,
    }
    return TableSchema.from_dict(data)


def lines(**extra: Any) -> TableSchema:  # noqa: ANN401
    data: dict[str, Any] = {
        "columns": [{"name": "line_id", "type": "bigint"}, {"name": "cust_no", "type": "bigint"}],
        "properties": MAPPED,
        "foreign_keys": {
            "fk_order": {"columns": ["cust_no"], "references": ORDERS, "ref_columns": ["cust_no"]},
        },
        **extra,
    }
    return TableSchema.from_dict(data)


def rename_map(**extra: Any) -> Any:  # noqa: ANN401
    tables = extra.pop("tables", {ORDERS: {"cust_no": "customer_id", "addr.zip": "postal_code"}})
    return parse_column_rename_map({"tables": tables, "rehearsal_schema": "c.scratch", **extra})


# --- parsing ---------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("data", "message"),
    [
        ({"tables": {}}, "non-empty"),
        ({"tables": {"s.t": {"a": "b"}}}, "three-part"),
        ({"tables": {ORDERS: {"a": "b.c"}}}, "one identifier"),
        ({"tables": {ORDERS: {"a b": "c"}}}, "column path"),
        ({"tables": {ORDERS: {"a": "A"}}}, "itself"),
        ({"tables": {ORDERS: {"a": "x", "b": "x"}}}, "share a target"),
        ({"tables": {ORDERS: {}}}, "at least one rename"),
        ({"tables": {ORDERS: {"a": "b"}, "C.S.ORDERS": {"x": "y"}}}, "twice"),
        ({"tables": {ORDERS: "a"}}, "old path"),
    ],
)
def test_malformed_maps_are_refused(data: dict[str, Any], message: str) -> None:
    with pytest.raises(ColumnRenameSpecError, match=message):
        parse_column_rename_map({"rehearsal_schema": "c.scratch", **data})


@pytest.mark.parametrize(
    ("extra", "message"),
    [
        ({"rehearsal_schema": "scratch"}, "two-part"),
        ({"rehearsal_schema": "c.s"}, "holds a mapped table"),
        ({"rehearsal_schema": "c.scratch", "watch_jobs": "nightly"}, "watch_jobs"),
        ({"rehearsal_schema": "c.scratch", "apply": True}, "unknown"),
    ],
)
def test_rehearsal_schema_and_options_are_checked(extra: dict[str, Any], message: str) -> None:
    with pytest.raises(ColumnRenameSpecError, match=message):
        parse_column_rename_map({"tables": {ORDERS: {"a": "b"}}, **extra})


def test_load_toml_and_json_maps(tmp_path: Path) -> None:
    toml = tmp_path / "renames.toml"
    toml.write_text(
        'rehearsal_schema = "c.scratch"\nwatch_jobs = ["nightly"]\n'
        '[tables."c.s.orders"]\ncust_no = "customer_id"\n"addr.zip" = "postal_code"\n[tables."c.s.lines"]\n',
        "utf-8",
    )
    loaded = load_column_rename_map(toml)
    assert loaded.tables == {ORDERS: {"cust_no": "customer_id", "addr.zip": "postal_code"}, LINES: {}}
    assert loaded.watch_jobs == ("nightly",)
    assert loaded.names == (ORDERS, LINES)
    js = tmp_path / "renames.json"
    js.write_text('{"tables": {"c.s.orders": {"a": "b"}}, "rehearsal_schema": "c.x"}', "utf-8")
    assert load_column_rename_map(js).rehearsal_schema == "c.x"
    assert load_column_rename_map(js).digest() != loaded.digest()
    with pytest.raises(ColumnRenameSpecError, match="cannot read"):
        load_column_rename_map(tmp_path / "absent.toml")


def test_final_paths_follow_a_renamed_parent() -> None:
    assert final_paths({"addr": "address", "addr.zip": "postal", "id": "key"}) == {
        "addr": "address",
        "addr.zip": "address.postal",
        "id": "key",
    }


# --- planning --------------------------------------------------------------------------------------------------------


def test_one_table_is_ordered_mapping_constraints_nested_renames_then_readds() -> None:
    plan = plan_column_renames(rename_map(), {ORDERS: orders()})
    assert not plan.refusals
    (table,) = plan.tables
    assert table.state == PENDING
    assert [o.description for o in table.operations] == [
        "enable column mapping by name (an irreversible protocol upgrade)",
        "drop primary key pk_orders",
        "drop check positive_cust (references a renamed column)",
        "drop check zip_len (references a renamed column)",
        "rename column addr.zip to postal_code",
        "rename column cust_no to customer_id",
        "add check positive_cust: customer_id > 0",
        "add check zip_len: length(addr.postal_code) = 5",
        "add primary key pk_orders (order_id, customer_id)",
    ]
    sql = [o.sql for o in table.operations]
    assert "'delta.columnMapping.mode' = 'name'" in sql[0]
    assert sql[4] == "ALTER TABLE `c`.`s`.`orders` RENAME COLUMN `addr`.`zip` TO `postal_code`"
    assert sql[-1] == "ALTER TABLE `c`.`s`.`orders` ADD CONSTRAINT `pk_orders` PRIMARY KEY (`order_id`, `customer_id`)"
    assert table.expected == {"cust_no": "customer_id", "addr.zip": "addr.postal_code"}
    assert table.fingerprint


def test_a_mapped_table_and_no_key_change_plan_only_the_rename() -> None:
    live = orders(properties=MAPPED, checks={}, primary_key=["order_id"])
    plan = plan_column_renames(rename_map(tables={ORDERS: {"cust_no": "customer_id"}}), {ORDERS: live})
    assert [o.description for o in plan.operations] == ["rename column cust_no to customer_id"]


def test_foreign_keys_are_dropped_first_and_readded_last_across_tables() -> None:
    tables = {ORDERS: {"cust_no": "customer_id"}, LINES: {"cust_no": "customer_no"}}
    plan = plan_column_renames(rename_map(tables=tables), {ORDERS: orders(properties=MAPPED), LINES: lines()})
    ops = plan.operations
    assert ops[0].phase == FK_DROP
    assert ops[0].sql == "ALTER TABLE `c`.`s`.`lines` DROP CONSTRAINT `fk_order`"
    assert ops[-1].phase == FK_ADD
    assert ops[-1].sql == (
        "ALTER TABLE `c`.`s`.`lines` ADD CONSTRAINT `fk_order` FOREIGN KEY (`customer_no`) "
        "REFERENCES `c`.`s`.`orders` (`customer_id`)"
    )
    assert ops.index(ops[-1]) > max(i for i, o in enumerate(ops) if o.table == LINES and o.phase != FK_ADD)


def test_a_consumer_table_without_renames_gets_its_foreign_key_rewired() -> None:
    tables = {ORDERS: {"cust_no": "customer_id"}, LINES: {}}
    plan = plan_column_renames(rename_map(tables=tables), {ORDERS: orders(properties=MAPPED), LINES: lines()})
    by = {t.table: t.state for t in plan.tables}
    assert by == {ORDERS: PENDING, LINES: DONE}
    assert [o.phase for o in plan.fk_drops + plan.fk_adds] == [FK_DROP, FK_ADD]
    assert "FOREIGN KEY (`cust_no`) REFERENCES `c`.`s`.`orders` (`customer_id`)" in plan.fk_adds[0].sql


def test_renames_already_done_are_skipped_and_a_finished_map_is_empty() -> None:
    live = TableSchema.from_dict(
        {
            "columns": [{"name": "customer_id", "type": "bigint"}, {"name": "order_id", "type": "bigint"}],
            "properties": MAPPED,
        }
    )
    plan = plan_column_renames(rename_map(tables={ORDERS: {"cust_no": "customer_id"}}), {ORDERS: live})
    assert plan.tables[0].state == DONE
    assert plan.tables[0].applied == ("cust_no",)
    assert plan.empty
    assert "already renamed: cust_no" in plan.to_text()


@pytest.mark.parametrize(
    ("live", "renames", "reason"),
    [
        (None, {"cust_no": "customer_id"}, "does not exist"),
        (orders(), {"missing": "x"}, "does not exist"),
        (orders(), {"cust_no": "order_id"}, "already exists"),
        (orders(key_name=None), {"cust_no": "customer_id"}, "constraint name is unknown"),
    ],
)
def test_refusals_name_the_table_and_the_reason(live: TableSchema | None, renames: dict[str, str], reason: str) -> None:
    plan = plan_column_renames(rename_map(tables={ORDERS: renames}), {ORDERS: live})
    assert plan.tables[0].state == REFUSED
    assert plan.refusals[0].startswith(f"{ORDERS}: ")
    assert reason in plan.refusals[0]
    assert plan.to_dict()["ok"] is False


def test_plan_serializes() -> None:
    data = plan_column_renames(rename_map(), {ORDERS: orders()}).to_dict()
    assert data["ok"] is True
    assert data["tables"][0]["renames"] == {"cust_no": "customer_id", "addr.zip": "postal_code"}  # type: ignore[index]


# --- rehearsal and apply (fake Spark) --------------------------------------------------------------------------------


def _name(text: str) -> str:
    return text.replace("`", "").lower()


@dataclass
class Table:
    schema: TableSchema
    rows: int
    versions: list[int] = field(default_factory=lambda: [0, 1])


class FakeSpark:
    """Tables as schemas, row counts and versions; understands exactly the SQL the rename plan issues."""

    def __init__(self, tables: dict[str, TableSchema]) -> None:
        self.tables = {k.lower(): Table(v, 7) for k, v in tables.items()}
        self.statements: list[str] = []
        self.fail_on: str | None = None
        self.catalog = self

    def tableExists(self, name: str) -> bool:  # noqa: N802 - Spark's API
        return name.lower() in self.tables

    def read(self, name: str) -> TableSchema:
        return self.tables[_name(name)].schema

    def _bump(self, name: str) -> None:
        table = self.tables[_name(name)]
        table.versions.append(table.versions[-1] + 1)

    def sql(self, statement: str) -> FakeSpark:
        self.statements.append(statement)
        if self.fail_on and self.fail_on in statement:
            msg = "injected failure"
            raise RuntimeError(msg)
        self._result: list[Any] = []
        if m := re.fullmatch(r"SELECT COUNT\(\*\) FROM (\S+)", statement):
            self._result = [(self.tables[_name(m[1])].rows,)]
        elif m := re.fullmatch(r"DESCRIBE HISTORY (\S+) LIMIT 1", statement):
            self._result = [{"version": self.tables[_name(m[1])].versions[-1]}]
        elif m := re.fullmatch(r"DROP TABLE IF EXISTS (\S+)", statement):
            self.tables.pop(_name(m[1]), None)
        elif m := re.fullmatch(r"CREATE TABLE (\S+) SHALLOW CLONE (\S+)", statement):
            source = self.tables[_name(m[2])]
            self.tables[_name(m[1])] = Table(source.schema, source.rows, [0])
        elif m := re.fullmatch(r"ALTER TABLE (\S+) RENAME COLUMN (\S+) TO (\S+)", statement):
            table = self.tables[_name(m[1])]
            table.schema = renamed_live(table.schema, {_name(m[2]): m[3].strip("`")})[0]
            self._bump(m[1])
        elif m := re.fullmatch(r"ALTER TABLE (\S+) (SET TBLPROPERTIES|DROP CONSTRAINT|ADD) .*", statement):
            self._bump(m[1])
        else:
            raise AssertionError(statement)
        return self

    def collect(self) -> list[Any]:
        return self._result

    @property
    def changes(self) -> list[str]:
        return [s for s in self.statements if not s.startswith(("SELECT", "DESCRIBE"))]


@dataclass
class Run:
    job_id: int
    run_id: int


class FakeJobs:
    def __init__(self, runs: list[Run], jobs: dict[int, dict[str, Any]]) -> None:
        self.runs, self.jobs = runs, jobs

    def list_runs(self, *, active_only: bool) -> list[Run]:
        assert active_only
        return self.runs

    def get(self, job_id: int) -> Any:  # noqa: ANN401
        return type("Job", (), {"settings": self.jobs[job_id]})()


class FakeWorkspace:
    def __init__(self, runs: list[Run] | None = None, jobs: dict[int, dict[str, Any]] | None = None) -> None:
        self.jobs = FakeJobs(runs or [], jobs or {})


def setup(tmp_path: Path, **extra: Any) -> tuple[FakeSpark, Any, Any, RenameJournal]:  # noqa: ANN401
    spark = FakeSpark({ORDERS: orders(), LINES: lines()})
    tables = extra.pop("tables", {ORDERS: {"cust_no": "customer_id", "addr.zip": "postal_code"}, LINES: {}})
    mapping = rename_map(tables=tables, **extra)
    plan = plan_live(spark, mapping, workspace=FakeWorkspace(), read=spark.read)
    return spark, mapping, plan, RenameJournal.read(tmp_path / "renames.journal.json")


def test_live_plan_reads_only_and_without_a_workspace_refuses() -> None:
    spark = FakeSpark({ORDERS: orders()})
    plan = plan_live(spark, rename_map(), read=spark.read)
    assert spark.changes == []
    assert plan.refusals == ("running jobs could not be checked (no workspace client)",)
    assert plan_live(spark, rename_map(), workspace=FakeWorkspace(), read=spark.read).refusals == ()


def test_a_running_job_on_a_mapped_table_refuses() -> None:
    spark = FakeSpark({ORDERS: orders()})
    workspace = FakeWorkspace([Run(1, 10)], {1: {"name": "load", "query": "select * from c.s.orders"}})
    plan = plan_live(spark, rename_map(), workspace=workspace, read=spark.read)
    assert plan.refusals == ("job load (run 10) is running and references c.s.orders",)


def test_apply_without_a_rehearsal_refuses_and_changes_nothing(tmp_path: Path) -> None:
    spark, _, plan, journal = setup(tmp_path)
    with pytest.raises(ColumnRenameBlockedError, match="no rehearsal; run it with --rehearse"):
        apply_column_renames(spark, plan, journal, read=spark.read)
    assert spark.changes == []
    assert apply_refusals(plan, journal) == (f"{ORDERS}: no rehearsal; run it with --rehearse first",)


def test_rehearsal_renames_a_clone_drops_it_and_records_the_result(tmp_path: Path) -> None:
    spark, _, plan, journal = setup(tmp_path)
    (result,) = rehearse(spark, plan, journal, read=spark.read, today="2026-12-06")
    assert result.passed, result.reason
    assert result.clone == "c.scratch._bs_rename_rehearsal_1_orders"
    assert result.not_rehearsed == (f"{LINES}: drop foreign key fk_order referencing c.s.orders (a renamed column)",
                                    f"{LINES}: add foreign key fk_order (cust_no) referencing c.s.orders")  # fmt: skip
    assert "c.scratch._bs_rename_rehearsal_1_orders" not in spark.tables
    assert _has_column(spark.read(ORDERS), "cust_no")
    assert not any(_name(s).startswith("alter table c.s.") for s in spark.changes)
    saved = json.loads((tmp_path / "renames.journal.json").read_text("utf-8"))
    assert saved["tables"]["c.s.orders"]["rehearsal"]["passed"] is True
    assert saved["tables"]["c.s.orders"]["rehearsal"]["fingerprint"] == plan.tables[0].fingerprint
    assert saved["tables"]["c.s.orders"]["rehearsal"]["date"] == "2026-12-06"


def test_a_failed_rehearsal_is_recorded_still_drops_the_clone_and_blocks_apply(tmp_path: Path) -> None:
    spark, _, plan, journal = setup(tmp_path)
    spark.fail_on = "RENAME COLUMN `cust_no`"
    (result,) = rehearse(spark, plan, journal, read=spark.read)
    assert not result.passed
    assert "injected failure" in result.reason
    assert not any(n.startswith("c.scratch.") for n in spark.tables)
    with pytest.raises(ColumnRenameBlockedError, match="the rehearsal failed"):
        apply_column_renames(spark, plan, journal, read=spark.read)


def test_rehearsal_refuses_a_refused_plan(tmp_path: Path) -> None:
    spark, _, plan, journal = setup(tmp_path, tables={ORDERS: {"absent": "x"}})
    with pytest.raises(ColumnRenameBlockedError, match="nothing was cloned"):
        rehearse(spark, plan, journal, read=spark.read)
    assert spark.changes == []


def test_apply_after_a_passing_rehearsal_records_the_restore_version_and_verifies(tmp_path: Path) -> None:
    spark, mapping, plan, journal = setup(tmp_path)
    rehearse(spark, plan, journal, read=spark.read)
    ran = apply_column_renames(spark, plan, journal, read=spark.read)
    assert ran[0] == f"{LINES}: drop foreign key fk_order referencing {ORDERS} (a renamed column)"
    assert ran[-1].startswith(f"{LINES}: add foreign key fk_order (cust_no) referencing")
    assert _has_column(spark.read(ORDERS), "customer_id")
    saved = json.loads((tmp_path / "renames.journal.json").read_text("utf-8"))
    entry = saved["tables"]["c.s.orders"]
    assert entry["restore_version"] == 1
    assert entry["restore"] == "RESTORE TABLE `c`.`s`.`orders` TO VERSION AS OF 1"
    assert entry["verified"] is True
    assert saved["tables"]["c.s.lines"]["restore_version"] == 1
    assert saved["program"]["done"] == len(plan.operations)
    again = plan_live(spark, mapping, workspace=FakeWorkspace(), read=spark.read)
    assert [t.state for t in again.tables] == [DONE, DONE]
    assert apply_column_renames(spark, again, RenameJournal.read(journal.path), read=spark.read) == ()


def test_a_table_changed_since_its_rehearsal_refuses(tmp_path: Path) -> None:
    spark, mapping, plan, journal = setup(tmp_path)
    rehearse(spark, plan, journal, read=spark.read)
    spark.tables[ORDERS].schema = orders(comment="changed")
    changed = plan_live(spark, mapping, workspace=FakeWorkspace(), read=spark.read)
    with pytest.raises(ColumnRenameBlockedError, match="changed since its rehearsal"):
        apply_column_renames(spark, changed, journal, read=spark.read)


def test_a_failed_apply_resumes_at_the_failed_statement(tmp_path: Path) -> None:
    spark, mapping, plan, journal = setup(tmp_path)
    rehearse(spark, plan, journal, read=spark.read)
    spark.fail_on = "ADD CONSTRAINT `zip_len`"
    with pytest.raises(RuntimeError, match="injected"):
        apply_column_renames(spark, plan, journal, read=spark.read)
    spark.fail_on = None
    resumed = RenameJournal.read(journal.path)
    assert resumed.table(ORDERS)["restore_version"] == 1
    replan = plan_live(spark, mapping, workspace=FakeWorkspace(), read=spark.read)
    ran = apply_column_renames(spark, replan, resumed, read=spark.read)
    assert ran[0] == f"{ORDERS}: add check zip_len: length(addr.postal_code) = 5"
    assert resumed.table(ORDERS)["verified"] is True
    assert resumed.table(ORDERS)["restore_version"] == 1
    assert resumed.program() is None


def test_a_resume_under_another_map_or_with_a_running_job_refuses(tmp_path: Path) -> None:
    spark, _, plan, journal = setup(tmp_path)
    rehearse(spark, plan, journal, read=spark.read)
    spark.fail_on = "RENAME COLUMN"
    with pytest.raises(RuntimeError):
        apply_column_renames(spark, plan, journal, read=spark.read)
    spark.fail_on = None
    other = plan_live(
        spark, rename_map(tables={ORDERS: {"order_id": "id"}}), workspace=FakeWorkspace(), read=spark.read
    )
    with pytest.raises(ColumnRenameBlockedError, match="another rename map"):
        apply_column_renames(spark, other, journal, read=spark.read)
    workspace = FakeWorkspace([Run(1, 10)], {1: {"name": "load", "query": "c.s.lines"}})
    busy = dataclasses.replace(plan, running=running_dependents(workspace, plan_map_names(plan)))
    with pytest.raises(ColumnRenameBlockedError, match="job load"):
        apply_column_renames(spark, busy, journal, read=spark.read)


def test_verification_failure_is_raised_and_reverified_on_resume(tmp_path: Path) -> None:
    spark, mapping, plan, journal = setup(tmp_path, tables={ORDERS: {"cust_no": "customer_id"}})
    rehearse(spark, plan, journal, read=spark.read)
    spark.tables[ORDERS].rows = 7
    original = spark.sql

    def shrinking(statement: str) -> FakeSpark:
        out = original(statement)
        if "ADD CONSTRAINT `pk_orders`" in statement:
            spark.tables[ORDERS].rows = 6
        return out

    spark.sql = shrinking  # type: ignore[method-assign]
    with pytest.raises(ColumnRenameVerificationError, match="6 rows after the renames, 7 before"):
        apply_column_renames(spark, plan, journal, read=spark.read)
    spark.tables[ORDERS].rows = 7
    replan = plan_live(spark, mapping, workspace=FakeWorkspace(), read=spark.read)
    assert apply_column_renames(spark, replan, journal, read=spark.read) == ()
    assert journal.table(ORDERS)["verified"] is True


def _has_column(schema: TableSchema, name: str) -> bool:
    return any(c.name == name for c in schema.columns)


def plan_map_names(plan: Any) -> Any:  # noqa: ANN401
    return type("Names", (), {"names": tuple(t.table for t in plan.tables), "watch_jobs": ()})()


# --- command line ----------------------------------------------------------------------------------------------------


def test_rename_columns_command_previews_rehearses_then_applies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from bricksmith.cli.main import main  # noqa: PLC0415

    spark = FakeSpark({ORDERS: orders(), LINES: lines()})
    monkeypatch.setattr("bricksmith.evolution.cli._relocation_clients", lambda _args: (spark, FakeWorkspace()))
    monkeypatch.setattr("bricksmith.evolution.cli._schema_reader", lambda _spark: spark.read)
    path = tmp_path / "renames.toml"
    path.write_text(
        'rehearsal_schema = "c.scratch"\n[tables."c.s.orders"]\ncust_no = "customer_id"\n[tables."c.s.lines"]\n',
        "utf-8",
    )
    assert main(["schema", "rename-columns", str(path)]) == 0
    out = capsys.readouterr().out
    assert "apply would refuse: c.s.orders: no rehearsal" in out
    assert "preview only" in out
    assert spark.changes == []
    assert main(["schema", "rename-columns", str(path), "--apply"]) == 4
    assert "no rehearsal" in capsys.readouterr().err
    assert spark.changes == []
    assert main(["schema", "rename-columns", str(path), "--rehearse"]) == 0
    out = capsys.readouterr().out
    assert "rehearsal c.s.orders on c.scratch._bs_rename_rehearsal_1_orders: passed" in out
    assert "not rehearsed: c.s.lines: add foreign key fk_order" in out
    assert main(["schema", "rename-columns", str(path), "--apply", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["restore"] == [
        "RESTORE TABLE `c`.`s`.`orders` TO VERSION AS OF 1",
        "RESTORE TABLE `c`.`s`.`lines` TO VERSION AS OF 1",
    ]
    assert payload["journal"] == str(tmp_path / "renames.journal.json")
    assert _has_column(spark.read(ORDERS), "customer_id")


def test_rename_columns_command_exits_4_on_a_refused_plan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from bricksmith.cli.main import main  # noqa: PLC0415

    spark = FakeSpark({ORDERS: orders()})
    monkeypatch.setattr("bricksmith.evolution.cli._relocation_clients", lambda _args: (spark, FakeWorkspace()))
    monkeypatch.setattr("bricksmith.evolution.cli._schema_reader", lambda _spark: spark.read)
    path = tmp_path / "renames.json"
    path.write_text('{"tables": {"c.s.orders": {"absent": "x"}}, "rehearsal_schema": "c.x"}', "utf-8")
    assert main(["schema", "rename-columns", str(path)]) == 4
    assert "refused: c.s.orders" in capsys.readouterr().out
    assert main(["schema", "rename-columns", str(path), "--rehearse"]) == 4
    assert spark.changes == []


def test_a_field_inside_an_array_of_structs_is_renamed_and_verified(tmp_path: Path) -> None:
    item = {"struct": [{"name": "sku", "type": "string"}]}
    live = TableSchema.from_dict(
        {
            "columns": [{"name": "id", "type": "bigint"}, {"name": "items", "type": {"array": item}}],
            "properties": MAPPED,
        }
    )
    spark = FakeSpark({ORDERS: live})
    mapping = rename_map(tables={ORDERS: {"items.element.sku": "product_code"}})
    plan = plan_live(spark, mapping, workspace=FakeWorkspace(), read=spark.read)
    assert [o.description for o in plan.operations] == ["rename column items.element.sku to product_code"]
    journal = RenameJournal.read(tmp_path / "j.json")
    assert rehearse(spark, plan, journal, read=spark.read)[0].passed
    apply_column_renames(spark, plan, journal, read=spark.read)
    assert journal.table(ORDERS)["verified"] is True
