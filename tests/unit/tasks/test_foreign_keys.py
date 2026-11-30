"""A Table declares foreign keys to other tasks' tables: they become reads, are checked and resolve in the plan."""

from __future__ import annotations

import textwrap
from typing import TYPE_CHECKING, ClassVar

import pytest

from bricksmith.errors import ValidationError
from bricksmith.graph import load_graph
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
