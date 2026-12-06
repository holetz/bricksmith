"""Column rename plan: map parsing and the per-table ordered plan (Spark-free, synthetic schemas)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.evolution.column_rename import (
    DONE,
    FK_ADD,
    FK_DROP,
    PENDING,
    REFUSED,
    ColumnRenameSpecError,
    final_paths,
    load_column_rename_map,
    parse_column_rename_map,
    plan_column_renames,
)
from bricksmith.evolution.model import TableSchema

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
