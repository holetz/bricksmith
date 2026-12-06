"""Schema entries that reference the registry: declaration, resolution and the consumers of a typeless column."""

from __future__ import annotations

import tomllib
from typing import ClassVar

import pytest

from bricksmith.errors import ValidationError
from bricksmith.evolution.declaration import declaration_from_options
from bricksmith.evolution.errors import SchemaSpecError
from bricksmith.evolution.types import parse_type
from bricksmith.registry import parse_registry, reference_of, resolve_schema
from bricksmith.storage import SparkTableIO, WriteSpecError, parse_write_spec, plan_write
from bricksmith.tasks import OverwriteTable
from bricksmith.tasks.tables import check_frame, column_types

REGISTRY = parse_registry(
    tomllib.loads(
        """
version = 1
[[columns]]
name = "order_id"
type = "bigint"
description = "Order key."
[[columns]]
name = "amount"
type = "decimal(18,2)"
description = "Order amount."
[tables."main.sales.orders"]
grain = ["order_id"]
[tables."main.sales.orders".columns.amount]
description = "Net amount."
"""
    )
)


class Orders(OverwriteTable):
    schema: ClassVar = {
        "order_id": {"registry": True},
        "total": {"registry": "amount", "comment": "Own comment."},
        "note": "string",
    }

    def build(self, ctx: object) -> object:  # noqa: ARG002
        return None


def _entries() -> list[dict[str, object]]:
    return list(Orders.declaration.options["schema"])  # pyright: ignore[reportArgumentType]


def test_a_referencing_entry_declares_without_a_type() -> None:
    assert _entries()[0] == {"name": "order_id", "registry": True}
    assert column_types(Orders.declaration.options) == {"order_id": "", "total": "", "note": "string"}


def test_registry_value_must_be_true_or_a_name() -> None:
    with pytest.raises(ValidationError, match="registry must be True or the name"):

        class _Bad(OverwriteTable):
            schema: ClassVar = {"a": {"registry": 3}}


def test_an_entry_with_neither_type_nor_reference_is_refused() -> None:
    with pytest.raises(ValidationError, match="needs a type string"):

        class _Bad(OverwriteTable):
            schema: ClassVar = {"a": {"comment": "x"}}


def test_resolution_inherits_type_and_comment_and_explicit_values_win() -> None:
    resolved, unknown = resolve_schema(_entries(), REGISTRY, "main.sales.orders")
    by_name = {item["name"]: item for item in resolved}
    assert unknown == []
    assert by_name["order_id"] == {"name": "order_id", "type": "bigint", "comment": "Order key."}
    assert by_name["total"]["type"] == "decimal(18,2)"
    assert by_name["total"]["comment"] == "Own comment."
    assert "registry" not in by_name["total"]


def test_table_override_applies_to_the_comment() -> None:
    resolved, _ = resolve_schema([{"name": "amount", "registry": True}], REGISTRY, "main.sales.orders")
    assert resolved[0]["comment"] == "Net amount."


def test_unknown_reference_is_reported() -> None:
    resolved, unknown = resolve_schema([{"name": "x", "registry": "ghost"}], REGISTRY)
    assert unknown == ["x -> ghost"]
    assert "type" not in resolved[0]


def test_reference_of() -> None:
    assert reference_of({"name": "a", "registry": True}) == "a"
    assert reference_of({"name": "a", "registry": "b"}) == "b"
    assert reference_of({"name": "a", "type": "string"}) is None


class _Frame:
    dtypes: ClassVar = [("order_id", "string"), ("total", "bigint"), ("note", "string")]


def test_frame_check_looks_only_at_presence_for_referenced_columns() -> None:
    check_frame("orders", column_types(Orders.declaration.options), _Frame())


def test_evolution_needs_the_registry_for_a_referenced_column() -> None:
    options = dict(Orders.declaration.options)
    with pytest.raises(SchemaSpecError, match="reference the registry"):
        declaration_from_options(options)
    declared = declaration_from_options(options, REGISTRY)
    assert {c.name: c.type for c in declared.schema.columns}["order_id"] == parse_type("bigint")


def test_a_write_without_a_resolved_type_is_refused() -> None:
    spec = parse_write_spec(Orders.declaration.options)
    with pytest.raises(WriteSpecError, match="reference the registry"):
        plan_write("main.sales.orders", spec, operation="overwrite", input_columns=["order_id", "total", "note"])


def test_the_backend_resolves_references_with_its_registry() -> None:
    backend = SparkTableIO(object(), registry=REGISTRY, registry_tables={"main.sales.orders": "main.sales.orders"})
    options = dict(Orders.declaration.options)
    resolved = backend._resolved("main.sales.orders", options)  # noqa: SLF001
    spec = parse_write_spec(resolved)
    assert spec.definition is not None
    assert {c.name: c.type for c in spec.definition.columns} == {
        "order_id": "bigint",
        "total": "decimal(18,2)",
        "note": "string",
    }


def test_the_backend_refuses_references_without_a_registry() -> None:
    with pytest.raises(WriteSpecError, match="has none"):
        SparkTableIO(object())._resolved("main.sales.orders", dict(Orders.declaration.options))  # noqa: SLF001
