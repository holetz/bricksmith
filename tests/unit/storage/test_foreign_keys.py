"""A declared table carries its foreign keys into the definition and creates them with the table."""

from __future__ import annotations

from typing import Any

import pytest

from bricksmith.storage import WriteSpecError, parse_write_spec, plan_write
from bricksmith.storage.plan import CREATE
from bricksmith.storage.spec import ForeignKey

SCHEMA: list[dict[str, Any]] = [
    {"name": "order_id", "type": "bigint"},
    {"name": "customer_id", "type": "bigint"},
    {"name": "region", "type": "string"},
]


def options(foreign_keys: object) -> dict[str, Any]:
    return {"write": "overwrite", "schema": SCHEMA, "primary_key": ["order_id"], "foreign_keys": foreign_keys}


def test_foreign_keys_are_parsed_sorted_by_name() -> None:
    spec = parse_write_spec(
        options(
            {
                "fk_region": {"columns": "region", "references": "main.s.regions", "ref_columns": ["code"]},
                "fk_customer": {"columns": ["customer_id"], "references": "main.s.customers"},
            }
        )
    )
    assert spec.definition is not None
    assert spec.definition.foreign_keys == (
        ForeignKey("fk_customer", ("customer_id",), "main.s.customers"),
        ForeignKey("fk_region", ("region",), "main.s.regions", ("code",)),
    )
    assert spec.definition.to_dict()["foreign_keys"] == {
        "fk_customer": {"columns": ["customer_id"], "references": "main.s.customers"},
        "fk_region": {"columns": ["region"], "references": "main.s.regions", "ref_columns": ["code"]},
    }


def test_a_table_without_foreign_keys_serializes_as_before() -> None:
    spec = parse_write_spec({"write": "overwrite", "schema": SCHEMA})
    assert spec.definition is not None
    assert "foreign_keys" not in spec.definition.to_dict()


def test_the_table_is_created_with_its_foreign_keys() -> None:
    spec = parse_write_spec(
        options(
            {
                "fk_customer": {
                    "columns": ["customer_id"],
                    "references": "main.s.customers",
                    "ref_columns": ["customer_id"],
                },
                "fk_region": {"columns": ["region"], "references": "main.s.regions"},
            }
        )
    )
    plan = plan_write("main.s.orders", spec, operation="overwrite", input_columns=("order_id", "customer_id", "region"))
    create = next(step.sql for step in plan.steps if step.kind == CREATE)
    assert create == (
        "CREATE TABLE `main`.`s`.`orders` (`order_id` bigint NOT NULL, `customer_id` bigint, `region` string, "
        "CONSTRAINT `pk_orders` PRIMARY KEY (`order_id`), "
        "CONSTRAINT `fk_customer` FOREIGN KEY (`customer_id`) REFERENCES `main`.`s`.`customers` (`customer_id`), "
        "CONSTRAINT `fk_region` FOREIGN KEY (`region`) REFERENCES `main`.`s`.`regions`)"
    )


@pytest.mark.parametrize(
    ("foreign_keys", "message"),
    [
        (["fk"], "must map a constraint name"),
        ({"fk-1": {"columns": ["region"], "references": "t"}}, "foreign key name must be a plain column name"),
        ({"fk": {"columns": ["region"]}}, "foreign key 'fk' references must be non-empty text"),
        ({"fk": {"references": "t"}}, "must be a mapping with columns"),
        ({"fk": {"columns": ["region"], "references": "t", "on": "x"}}, "must be a mapping with columns"),
        ({"fk": {"columns": [], "references": "t"}}, "needs at least one column"),
        ({"fk": {"columns": ["region"], "references": "t", "ref_columns": ["a", "b"]}}, "1 column(s) but 2"),
        ({"fk": {"columns": ["missing"], "references": "t"}}, "not in schema: ['missing']"),
    ],
)
def test_an_invalid_foreign_key_is_refused(foreign_keys: object, message: str) -> None:
    with pytest.raises(WriteSpecError) as caught:
        parse_write_spec(options(foreign_keys))
    assert message in str(caught.value)
