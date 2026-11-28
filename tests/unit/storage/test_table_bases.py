"""Table bases: typed attributes become write options, a schema check guards the write, slices on any layout."""
# ruff: noqa: ARG002 - synthetic builds ignore the context

from __future__ import annotations

import textwrap
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, ClassVar

import pytest

from bricksmith.errors import ValidationError
from bricksmith.storage import parse_write_spec, plan_write
from bricksmith.tasks import (
    AppendTable,
    MaterializedView,
    MergeTable,
    OverwriteTable,
    Scd2Table,
    SliceTable,
    SqlFunction,
    StaticTable,
    Table,
    View,
)
from bricksmith.tasks.discovery import discover
from bricksmith.tasks.project import load_project

if TYPE_CHECKING:
    from pathlib import Path

SCHEMA: dict[str, Any] = {"id": "bigint", "day": "date", "amount": {"type": "decimal(10,2)", "comment": "net"}}


class Frame:
    def __init__(self, dtypes: list[tuple[str, str]]) -> None:
        self.dtypes = dtypes


class Ctx:
    def __init__(self) -> None:
        self.entry = SimpleNamespace(targets=[SimpleNamespace(name="main.s.orders")])
        self.writes: list[tuple[str, object]] = []

    def write(self, name: str, data: object) -> None:
        self.writes.append((name, data))


def test_each_strategy_base_derives_its_kind_and_write_strategy() -> None:
    class Full(OverwriteTable):
        schema = SCHEMA

    class Seed(StaticTable):
        schema = SCHEMA
        force = True

    class Daily(SliceTable):
        schema = SCHEMA
        partition_by = "day"

    class Orders(MergeTable):
        schema = SCHEMA
        keys = ("id",)
        update_columns = ("amount",)

    class Events(AppendTable):
        schema = SCHEMA
        allow_duplicates = True

    class History(Scd2Table):
        schema = SCHEMA
        keys = "id"
        tracked = ("amount",)
        effective = "day"

    found = {
        cls.declaration.kind: cls.declaration.options["write"] for cls in (Full, Seed, Daily, Orders, Events, History)
    }
    assert found == {
        "overwrite_table": "overwrite",
        "static_table": "static_refresh",
        "slice_table": "replace_partitions",
        "merge_table": "merge",
        "append_table": "append",
        "scd2_table": "scd2",
    }
    assert Seed.declaration.options["force"] is True
    assert Orders.declaration.options["update_columns"] == ["amount"]
    assert parse_write_spec(Orders.declaration.options).keys == ("id",)
    assert History.declaration.options["current"] == "is_current"


def test_table_attributes_become_ordered_schema_and_description_options() -> None:
    class Orders(MergeTable):
        schema = SCHEMA
        keys = ("id",)
        comment = "orders by day"
        primary_key = ("id",)
        checks: ClassVar = {"positive": "amount > 0"}
        properties: ClassVar = {"quality": "silver"}
        cluster_by = ("day",)
        input_checks = ("id IS NOT NULL",)
        evolution: ClassVar = {"destructive": False}

    options = Orders.declaration.options
    assert options["schema"] == [
        {"name": "id", "type": "bigint"},
        {"name": "day", "type": "date"},
        {"name": "amount", "type": "decimal(10,2)", "comment": "net"},
    ]
    assert (options["comment"], options["primary_key"], options["cluster_by"]) == ("orders by day", ["id"], ["day"])
    assert (options["checks"], options["properties"]) == ({"positive": "amount > 0"}, {"quality": "silver"})
    assert parse_write_spec(options).input_checks == ("id IS NOT NULL",)


def test_a_project_base_shares_defaults_and_subclasses_override_them() -> None:
    class SilverTable(MergeTable):
        abstract = True
        keys = ("id",)
        cluster_by = "auto"
        on_empty = "skip"

    class Orders(SilverTable):
        schema = SCHEMA

    class Refunds(SilverTable):
        schema = SCHEMA
        on_empty = "fail"

    assert not hasattr(SilverTable, "declaration")
    assert (Orders.declaration.options["on_empty"], Orders.declaration.options["cluster_by"]) == ("skip", "auto")
    assert Refunds.declaration.options["on_empty"] == "fail"
    assert parse_write_spec(Orders.declaration.options).cluster_auto


@pytest.mark.parametrize(
    ("base", "attributes", "message"),
    [
        (Table, {"schema": SCHEMA}, "Table is abstract"),
        (MergeTable, {}, "declares schema"),
        (MergeTable, {"schema": SCHEMA}, "merge needs keys"),
        (AppendTable, {"schema": SCHEMA}, "allow_duplicates"),
        (Scd2Table, {"schema": SCHEMA, "keys": "id"}, "tracked columns and an effective column"),
        (
            MergeTable,
            {"schema": SCHEMA, "keys": "missing"},
            r"keys names columns that are not in schema: \['missing'\]",
        ),
        (OverwriteTable, {"schema": SCHEMA, "partition_by": "day", "cluster_by": "auto"}, "not both"),
        (OverwriteTable, {"schema": SCHEMA, "cluster_by": ("nope",)}, "cluster_by names columns"),
        (OverwriteTable, {"schema": {"id": "no such type<"}}, "cannot parse type"),
        (OverwriteTable, {"schema": {"id": {"type": "int", "pk": True}}}, "unknown keys"),
        (OverwriteTable, {"schema": SCHEMA, "outputs": ("a", "b")}, "exactly one output"),
        (OverwriteTable, {"schema": SCHEMA, "on_empty": "ignore"}, "on_empty must be one of"),
        (OverwriteTable, {"schema": SCHEMA, "evolution": {"unknown": 1}}, "unknown evolution keys"),
        (SliceTable, {"schema": SCHEMA}, "replace_partitions needs"),
        (
            Scd2Table,
            {"schema": {**SCHEMA, "is_current": "boolean"}, "keys": "id", "tracked": "amount", "effective": "day"},
            "generated scd2 columns",
        ),
        (SqlFunction, {}, "function needs returns"),
    ],
)
def test_invalid_declarations_fail_when_the_class_is_created(
    base: type[Table], attributes: dict[str, object], message: str
) -> None:
    with pytest.raises(ValidationError, match=message):
        type("Orders", (base,), attributes)


def test_run_checks_the_built_frame_against_schema_before_writing() -> None:
    good = Frame([("id", "bigint"), ("day", "date"), ("amount", "decimal(10,2)")])

    class Orders(OverwriteTable):
        schema = SCHEMA
        frame: ClassVar[object] = good

        def build(self, ctx: object) -> object:
            return self.frame

    ctx = Ctx()
    assert Orders().run(ctx) is good  # type: ignore[arg-type]
    assert ctx.writes == [("main.s.orders", good)]

    Orders.frame = Frame([("id", "int"), ("amount", "decimal(10,2)"), ("note", "string")])
    with pytest.raises(ValidationError) as error:
        Orders().run(ctx)  # type: ignore[arg-type]
    assert error.value.message == (
        "orders: the built frame does not match schema "
        "(missing: day; wrong type: id (declared bigint, built int); extra: note)"
    )
    assert len(ctx.writes) == 1


def test_scd2_checks_only_the_built_columns() -> None:
    class History(Scd2Table):
        schema = SCHEMA
        keys = "id"
        tracked = ("amount",)
        effective = "day"

        def build(self, ctx: object) -> object:
            return Frame([("id", "long"), ("day", "date"), ("amount", "decimal(10,2)")])

    History().run(Ctx())  # type: ignore[arg-type]


def test_slice_table_replaces_listed_values_on_a_clustered_table() -> None:
    class Daily(SliceTable):
        schema = SCHEMA
        cluster_by = ("day",)
        partitions: ClassVar = ({"day": "2024-01-02"},)

    spec = parse_write_spec(Daily.declaration.options)
    plan = plan_write("main.s.daily", spec, operation=spec.strategy, input_columns=list(SCHEMA), target_columns=None)
    mutate = [step.sql for step in plan.steps if step.kind == "mutate"]
    assert mutate == [
        "INSERT INTO `main`.`s`.`daily` REPLACE WHERE (`day` = '2024-01-02') SELECT `id`, `day`, `amount` FROM {input}"
    ]


def test_slice_table_replaces_a_window_on_a_plain_table() -> None:
    class Recent(SliceTable):
        schema = SCHEMA
        window: ClassVar = {"column": "day", "start": "2024-01-01", "end": "2024-02-01"}
        late_input = "drop"

    spec = parse_write_spec(Recent.declaration.options)
    plan = plan_write("t", spec, operation=spec.strategy, input_columns=list(SCHEMA), target_columns=list(SCHEMA))
    assert "REPLACE WHERE `day` >= '2024-01-01' AND `day` < '2024-02-01'" in plan.mutating_steps[0].sql
    assert plan.input_filter == "`day` >= '2024-01-01'"


def test_sql_objects_write_the_text_build_returns() -> None:
    class Active(View):
        def build(self, ctx: object) -> str:
            return "SELECT * FROM orders WHERE active"

    class Totals(MaterializedView):
        def build(self, ctx: object) -> str:
            return "SELECT day, sum(amount) FROM orders GROUP BY day"

    class Net(SqlFunction):
        params = "amount DECIMAL(10,2)"
        returns = "DECIMAL(10,2)"

        def build(self, ctx: object) -> str:
            return "amount * 0.9"

    ctx = Ctx()
    for cls in (Active, Totals, Net):
        cls().run(ctx)  # type: ignore[arg-type]
    assert [cls.declaration.kind for cls in (Active, Totals, Net)] == ["view", "materialized_view", "sql_function"]
    assert Net.declaration.options == {
        "params": "amount DECIMAL(10,2)",
        "returns": "DECIMAL(10,2)",
        "write": "function",
    }
    assert ctx.writes[0] == ("main.s.orders", "SELECT * FROM orders WHERE active")


def test_discovery_reads_table_attributes_and_reports_the_same_errors(tmp_path: Path) -> None:
    files = {
        "catalogs/main/s/orders.py": """
            from bricksmith.tasks import MergeTable

            class SilverTable(MergeTable):
                abstract = True
                keys = ("id",)
                cluster_by = "auto"

            class Orders(SilverTable):
                schema = {"id": "bigint", "amount": "double"}

                def build(self, ctx):
                    return ctx.read("raw_orders")

            class Broken(MergeTable):
                schema = {"id": "bigint"}
        """,
    }
    for relative, text in files.items():
        path = tmp_path / relative
        path.parent.mkdir(parents=True)
        path.write_text(textwrap.dedent(text), encoding="utf-8")
    discovery = discover(load_project(tmp_path))

    class Orders(MergeTable):
        keys = ("id",)
        cluster_by = "auto"
        schema: ClassVar = {"id": "bigint", "amount": "double"}

    (definition,) = discovery.definitions
    assert definition.declaration == Orders.declaration
    assert {site.reference for site in definition.reads} == {"raw_orders"}
    assert [(d.code, d.message) for d in discovery.diagnostics] == [("invalid_declaration", "broken: merge needs keys")]
