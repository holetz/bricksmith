"""Declared foreign keys are part of the table schema: missing ones are added, changed ones replaced."""

from __future__ import annotations

import textwrap
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.evolution import SchemaSpecError, TableSchema, plan_migration
from bricksmith.evolution.declaration import task_declaration
from bricksmith.evolution.diff import ADD_FOREIGN_KEY, CHANGE_FOREIGN_KEY, diff_schemas
from bricksmith.graph import load_graph
from bricksmith.storage.spec import ForeignKey

if TYPE_CHECKING:
    from pathlib import Path

COLUMNS: list[dict[str, Any]] = [
    {"name": "order_id", "type": "bigint"},
    {"name": "customer_id", "type": "bigint"},
]
ADD_SQL = (
    "ALTER TABLE `main`.`s`.`orders` ADD CONSTRAINT `fk_customer` FOREIGN KEY (`customer_id`) "
    "REFERENCES `main`.`s`.`customers` (`customer_id`)"
)
CUSTOMER = {"columns": ["customer_id"], "references": "main.s.customers", "ref_columns": ["customer_id"]}


def schema(foreign_keys: dict[str, Any] | None = None) -> TableSchema:
    data: dict[str, Any] = {"columns": COLUMNS}
    if foreign_keys is not None:
        data["foreign_keys"] = foreign_keys
    return TableSchema.from_dict(data)


def test_foreign_keys_round_trip_and_stay_out_of_a_schema_without_them() -> None:
    declared = schema({"fk_customer": CUSTOMER})
    assert declared.foreign_keys == {
        "fk_customer": ForeignKey("fk_customer", ("customer_id",), "main.s.customers", ("customer_id",))
    }
    assert TableSchema.from_dict(declared.to_dict()) == declared
    assert "foreign_keys" not in schema().to_dict()


@pytest.mark.parametrize(
    ("foreign_keys", "message"),
    [
        ({"fk": {"columns": ["other"], "references": "t"}}, "must list declared columns"),
        ({"fk": {"columns": ["customer_id"]}}, "references must be non-empty text"),
    ],
)
def test_an_invalid_foreign_key_is_refused(foreign_keys: dict[str, Any], message: str) -> None:
    with pytest.raises(SchemaSpecError, match=message):
        schema(foreign_keys)


def test_a_missing_foreign_key_is_added_after_the_keys() -> None:
    plan = plan_migration("main.s.orders", schema({"fk_customer": CUSTOMER}), schema({}))
    assert [(o.kind, o.classification) for o in plan.operations] == [(ADD_FOREIGN_KEY, "compatible")]
    assert [s.sql for s in plan.steps] == [ADD_SQL]


def test_a_matching_live_foreign_key_is_left_alone() -> None:
    live = schema({"fk_customer": {**CUSTOMER, "references": "MAIN.s.Customers"}, "fk_other": CUSTOMER})
    assert diff_schemas(schema({"fk_customer": CUSTOMER}), live) == []
    assert plan_migration("main.s.orders", schema(), live).empty


def test_a_changed_foreign_key_is_dropped_and_added_again() -> None:
    live = schema({"fk_customer": {**CUSTOMER, "references": "main.s.clients"}})
    changes = diff_schemas(schema({"fk_customer": CUSTOMER}), live)
    assert [c.kind for c in changes] == [CHANGE_FOREIGN_KEY]
    plan = plan_migration("main.s.orders", schema({"fk_customer": CUSTOMER}), live)
    assert [s.sql for s in plan.steps] == [
        "ALTER TABLE `main`.`s`.`orders` DROP CONSTRAINT `fk_customer`",
        ADD_SQL,
    ]


def test_the_schema_command_declaration_references_physical_tables(tmp_path: Path) -> None:
    files = {
        "customers.py": """
            from bricksmith.tasks import OverwriteTable

            class Customers(OverwriteTable):
                schema = {"customer_id": "bigint"}
                primary_key = "customer_id"
        """,
        "orders.py": """
            from bricksmith.tasks import OverwriteTable

            class Orders(OverwriteTable):
                schema = {"order_id": "bigint", "customer_id": "bigint"}
                foreign_keys = {"fk_customer": {"columns": "customer_id", "references": "customers"}}
        """,
    }
    for name, text in files.items():
        path = tmp_path / "catalogs/main/sales" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(text), encoding="utf-8")
    target, declaration = task_declaration(load_graph(tmp_path), "main.sales.orders")
    assert target == "main.sales.orders"
    assert declaration.schema.foreign_keys == {
        "fk_customer": ForeignKey("fk_customer", ("customer_id",), "main.sales.customers", ("customer_id",))
    }
