"""A Table declares foreign keys to other tasks' tables: they become reads, are checked and resolve in the plan."""

from __future__ import annotations

import textwrap
from typing import TYPE_CHECKING, ClassVar

import pytest

from bricksmith.context import ExecutionContext
from bricksmith.errors import ValidationError
from bricksmith.graph import load_graph
from bricksmith.plan import build_plan
from bricksmith.storage import parse_write_spec, plan_write
from bricksmith.tasks import OverwriteTable

if TYPE_CHECKING:
    from pathlib import Path

CUSTOMERS = """
    from bricksmith.tasks import OverwriteTable

    class Customers(OverwriteTable):
        schema = {"customer_id": "bigint", "name": "string"}
        primary_key = ("customer_id",)

        def build(self, ctx):
            return None
"""
ORDERS = """
    from bricksmith.tasks import OverwriteTable

    class Orders(OverwriteTable):
        schema = {"order_id": "bigint", "customer_id": "bigint"}
        primary_key = ("order_id",)
        foreign_keys = {FOREIGN_KEYS}

        def build(self, ctx):
            return None
"""


FOREIGN_KEYS = '{"fk_customer": {"columns": "customer_id", "references": "customers"}}'


def project(root: Path, foreign_keys: str = FOREIGN_KEYS) -> Path:
    files = {"customers.py": CUSTOMERS, "orders.py": ORDERS.replace("{FOREIGN_KEYS}", foreign_keys)}
    for name, text in files.items():
        path = root / "catalogs/main/sales" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(text), encoding="utf-8")
    return root


def test_a_referenced_output_becomes_a_read_without_repeating_it() -> None:
    class Orders(OverwriteTable):
        schema: ClassVar = {"order_id": "bigint", "customer_id": "bigint", "region": "string"}
        reads = ("customers",)
        foreign_keys: ClassVar = {
            "fk_customer": {"columns": ["customer_id"], "references": "customers"},
            "fk_region": {"columns": "region", "references": "regions", "ref_columns": ["code"]},
        }

    assert Orders.declaration.reads == ("customers", "regions")
    assert Orders.declaration.options["foreign_keys"] == {
        "fk_customer": {"columns": ["customer_id"], "references": "customers"},
        "fk_region": {"columns": "region", "references": "regions", "ref_columns": ["code"]},
    }


@pytest.mark.parametrize(
    ("foreign_keys", "message"),
    [
        ({"fk": {"columns": ["missing"], "references": "customers"}}, r"not in schema: \['missing'\]"),
        ({"fk": {"columns": ["customer_id"]}}, "references must be non-empty text"),
        ({"fk": {"columns": ["customer_id"], "references": "orders"}}, "not this task's own output"),
    ],
)
def test_an_invalid_foreign_key_fails_at_class_creation(foreign_keys: dict[str, object], message: str) -> None:
    attributes = {"schema": {"order_id": "bigint", "customer_id": "bigint"}, "foreign_keys": foreign_keys}
    with pytest.raises(ValidationError, match=message):
        type("Orders", (OverwriteTable,), attributes)


def test_discovery_orders_the_referenced_table_first(tmp_path: Path) -> None:
    graph = load_graph(project(tmp_path))
    assert graph.ok, [d.message for d in graph.errors]
    edges = {(e.reference, e.producer) for e in graph.edges if e.consumer == "main.sales.orders"}
    assert edges == {("customers", "main.sales.customers")}
    assert graph.order().index("main.sales.customers") < graph.order().index("main.sales.orders")


def test_the_plan_resolves_the_physical_table_and_the_referenced_key(tmp_path: Path) -> None:
    context = ExecutionContext(environment="dev", catalogs={"main": "dev_main"})
    graph = load_graph(project(tmp_path), context=context)
    plan = build_plan(graph, roots=["main.sales.orders"])
    options = plan.entry("main.sales.orders").targets[0].options
    assert options["foreign_keys"] == {
        "fk_customer": {
            "columns": ["customer_id"],
            "references": "dev_main.sales.customers",
            "ref_columns": ["customer_id"],
        }
    }
    spec = parse_write_spec(options)
    steps = plan_write(
        "dev_main.sales.orders", spec, operation=spec.strategy, input_columns=("order_id", "customer_id")
    ).steps
    create = next(step for step in steps if step.kind == "create")
    assert (
        "CONSTRAINT `fk_customer` FOREIGN KEY (`customer_id`) "
        "REFERENCES `dev_main`.`sales`.`customers` (`customer_id`)" in create.sql
    )


@pytest.mark.parametrize(
    ("foreign_keys", "message"),
    [
        (
            '{"fk": {"columns": "customer_id", "references": "customers", "ref_columns": ["name"]}}',
            "ref_columns ['name'] are not the primary key ['customer_id'] of main.sales.customers",
        ),
        (
            '{"fk": {"columns": ["customer_id", "order_id"], "references": "customers"}}',
            "2 column(s) cannot reference the 1-column key of main.sales.customers",
        ),
    ],
)
def test_a_key_that_is_not_the_referenced_primary_key_is_a_graph_error(
    tmp_path: Path, foreign_keys: str, message: str
) -> None:
    graph = load_graph(project(tmp_path, foreign_keys))
    found = [(d.code, d.subject, d.message) for d in graph.errors]
    assert found == [("invalid_foreign_key", "main.sales.orders -> fk", f"foreign key fk: {message}")]


def test_a_referenced_table_without_a_primary_key_is_a_graph_error(tmp_path: Path) -> None:
    root = project(tmp_path)
    customers = root / "catalogs/main/sales/customers.py"
    customers.write_text(customers.read_text(encoding="utf-8").replace('primary_key = ("customer_id",)', ""))
    graph = load_graph(root)
    assert [(d.code, d.message) for d in graph.errors] == [
        ("invalid_foreign_key", "foreign key fk_customer: main.sales.customers declares no primary_key to reference")
    ]


def test_a_qualified_reference_to_another_schema_is_not_a_self_reference() -> None:
    class Orders(OverwriteTable):
        schema: ClassVar = {"order_id": "bigint"}
        foreign_keys: ClassVar = {"fk_archive": {"columns": "order_id", "references": "archive.orders"}}

    assert Orders.declaration.reads == ("archive.orders",)
