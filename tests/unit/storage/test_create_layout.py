"""A table is created from its full declaration with its physical layout; its checks are added right after."""

from __future__ import annotations

from typing import Any, ClassVar

import pytest

from bricksmith.storage import WriteSpecError, parse_write_spec, plan_write
from bricksmith.storage.plan import CREATE, MUTATE
from bricksmith.tasks import MergeTable, OverwriteTable, Scd2Table, SliceTable, Table

SCHEMA: dict[str, Any] = {
    "id": {"type": "bigint", "nullable": False, "comment": "order id"},
    "day": "date",
    "amount": "decimal(10,2)",
}
COLUMNS = "`id` bigint NOT NULL COMMENT 'order id', `day` date, `amount` decimal(10,2)"


def steps(cls: type[Table], kind: str, *, input_columns: tuple[str, ...] = ("amount", "day", "id")) -> list[str]:
    spec = parse_write_spec(cls.declaration.options)
    plan = plan_write("main.s.orders", spec, operation=spec.strategy, input_columns=input_columns)
    return [step.sql for step in plan.steps if step.kind == kind]


def test_a_merge_table_is_created_from_its_full_declaration() -> None:
    class Orders(MergeTable):
        schema = SCHEMA
        keys = "id"
        comment = "orders by day"
        primary_key = ("id", "day")
        checks: ClassVar = {"positive": "amount > 0", "recent": "day > '2020-01-01'"}
        properties: ClassVar = {"quality": "silver"}
        cluster_by = ("day",)

    create = (
        "CREATE TABLE `main`.`s`.`orders` (`id` bigint NOT NULL COMMENT 'order id', `day` date NOT NULL, "
        "`amount` decimal(10,2), CONSTRAINT `pk_orders` PRIMARY KEY (`id`, `day`)) CLUSTER BY (`day`) "
        "COMMENT 'orders by day' TBLPROPERTIES ('quality' = 'silver')"
    )
    assert steps(Orders, CREATE) == [
        create,
        "ALTER TABLE `main`.`s`.`orders` ADD CONSTRAINT `positive` CHECK (amount > 0)",
        "ALTER TABLE `main`.`s`.`orders` ADD CONSTRAINT `recent` CHECK (day > '2020-01-01')",
    ]
    assert steps(Orders, MUTATE)[0].startswith(
        "MERGE INTO `main`.`s`.`orders` AS t USING {input} AS s ON t.`id` = s.`id` "
        "WHEN MATCHED THEN UPDATE SET t.`day` = s.`day`, t.`amount` = s.`amount` "
        "WHEN NOT MATCHED THEN INSERT (`id`, `day`, `amount`)"
    )


@pytest.mark.parametrize(
    ("layout", "clause"),
    [
        ({"partition_by": "day"}, " PARTITIONED BY (`day`)"),
        ({"cluster_by": "auto"}, " CLUSTER BY AUTO"),
        ({"cluster_by": ("day", "id")}, " CLUSTER BY (`day`, `id`)"),
        ({}, ""),
    ],
)
def test_the_layout_is_part_of_the_create_statement(layout: dict[str, object], clause: str) -> None:
    daily = type(
        "Daily",
        (SliceTable,),
        {"schema": SCHEMA, "window": {"column": "day", "start": "2024-01-01", "end": "2024-01-02"}, **layout},
    )
    assert steps(daily, CREATE) == [f"CREATE TABLE `main`.`s`.`orders` ({COLUMNS}){clause}"]


def test_an_overwrite_table_is_created_then_filled_in_declaration_order() -> None:
    class Orders(OverwriteTable):
        schema = SCHEMA
        cluster_by = "auto"

    assert steps(Orders, CREATE) == [f"CREATE TABLE `main`.`s`.`orders` ({COLUMNS}) CLUSTER BY AUTO"]
    assert steps(Orders, MUTATE) == ["INSERT INTO `main`.`s`.`orders` SELECT `id`, `day`, `amount` FROM {input}"]


def test_an_existing_table_is_never_recreated() -> None:
    class Orders(OverwriteTable):
        schema = SCHEMA

    spec = parse_write_spec(Orders.declaration.options)
    plan = plan_write("t", spec, operation=spec.strategy, input_columns=list(SCHEMA), target_columns=list(SCHEMA))
    assert [step.kind for step in plan.steps] == [MUTATE]
    assert plan.steps[0].sql.startswith("INSERT OVERWRITE")


def test_scd2_creates_its_generated_history_columns() -> None:
    class History(Scd2Table):
        schema: ClassVar = {"id": "bigint", "status": "string", "changed_at": "timestamp"}
        keys = "id"
        tracked = "status"
        effective = "changed_at"
        partition_by = "status"

    created = steps(History, CREATE, input_columns=("id", "status", "changed_at"))
    expected = (
        "CREATE TABLE `main`.`s`.`orders` (`id` bigint, `status` string, `changed_at` timestamp, "
        "`valid_from` timestamp, `valid_to` timestamp, `is_current` boolean) PARTITIONED BY (`status`)"
    )
    assert created == [expected]


def test_an_input_that_differs_from_the_declared_schema_is_refused() -> None:
    class Orders(OverwriteTable):
        schema = SCHEMA

    with pytest.raises(WriteSpecError, match=r"missing \['amount'\], extra \['note'\]"):
        steps(Orders, CREATE, input_columns=("id", "day", "note"))


def test_without_a_schema_the_table_is_shaped_like_the_input_with_its_layout() -> None:
    spec = parse_write_spec({"write": "merge", "keys": ["id"], "cluster_by": "auto"})
    plan = plan_write("t", spec, operation="merge", input_columns=["id", "v"])
    assert [s.sql for s in plan.steps if s.kind == CREATE] == [
        "CREATE TABLE `t` CLUSTER BY AUTO AS SELECT `id`, `v` FROM {input} WHERE 1 = 0"
    ]


def test_an_empty_evolution_policy_still_enables_evolution() -> None:
    class Orders(OverwriteTable):
        schema = SCHEMA
        evolution: ClassVar = {}

    assert Orders.declaration.options["evolution"] == {}
