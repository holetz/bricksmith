"""A Table task's attributes are its declared TableSchema; the schema commands accept its task id."""

from __future__ import annotations

import json
import textwrap
from typing import TYPE_CHECKING, ClassVar

import pytest

from bricksmith.cli.main import main
from bricksmith.evolution import SchemaSpecError, TableSchema, bridge
from bricksmith.evolution.declaration import declaration_from_options, task_declaration
from bricksmith.graph import load_graph
from bricksmith.tasks import MergeTable, Scd2Table, View

if TYPE_CHECKING:
    from pathlib import Path

TASK = """
    from bricksmith.tasks import MergeTable

    class Orders(MergeTable):
        keys = ("id",)
        comment = "orders"
        primary_key = ("id",)
        checks = {"positive": "amount > 0"}
        properties = {"quality": "silver"}
        schema = {
            "id": {"type": "bigint", "nullable": False, "tags": {"pii": "no"}},
            "amount": {"type": "decimal(10,2)", "comment": "net"},
        }
        evolution = {"renames": {"total": "amount"}}
        maintenance = {"vacuum": {"retain_hours": 200}}
"""


def project(root: Path) -> Path:
    path = root / "catalogs/main/sales/orders.py"
    path.parent.mkdir(parents=True)
    path.write_text(textwrap.dedent(TASK), encoding="utf-8")
    return root


def test_table_attributes_make_the_declared_schema_and_policies() -> None:
    class Orders(MergeTable):
        keys = ("id",)
        comment = "orders"
        primary_key = ("id",)
        checks: ClassVar = {"positive": "amount > 0"}
        properties: ClassVar = {"quality": "silver"}
        schema: ClassVar = {
            "id": {"type": "bigint", "nullable": False, "tags": {"pii": "no"}},
            "amount": {"type": "decimal(10,2)", "comment": "net"},
        }
        evolution: ClassVar = {"renames": {"total": "amount"}}
        maintenance: ClassVar = {"vacuum": {"retain_hours": 200}}

    declaration = declaration_from_options(Orders.declaration.options)
    assert declaration.schema == TableSchema.from_dict(
        {
            "columns": [
                {"name": "id", "type": "bigint", "nullable": False},
                {"name": "amount", "type": "decimal(10,2)", "comment": "net"},
            ],
            "comment": "orders",
            "primary_key": ["id"],
            "checks": {"positive": "amount > 0"},
            "properties": {"quality": "silver"},
        }
    )
    assert declaration.policy.renames == {"total": "amount"}
    assert declaration.maintenance.vacuum is not None


def test_scd2_adds_its_generated_history_columns() -> None:
    class History(Scd2Table):
        schema: ClassVar = {"id": "bigint", "status": "string", "changed_at": "timestamp"}
        keys = "id"
        tracked = "status"
        effective = "changed_at"
        current = "active"

    columns = declaration_from_options(History.declaration.options).schema.columns
    assert [(c.name, c.type.to_json()) for c in columns] == [
        ("id", "long"),
        ("status", "string"),
        ("changed_at", "timestamp"),
        ("valid_from", "timestamp"),
        ("valid_to", "timestamp"),
        ("active", "boolean"),
    ]


def test_a_task_without_a_schema_has_no_declaration() -> None:
    class Active(View):
        def build(self, ctx: object) -> str:
            return str(ctx)

    with pytest.raises(SchemaSpecError, match="declares no schema"):
        declaration_from_options(Active.declaration.options)


def test_a_task_id_resolves_to_its_physical_table(tmp_path: Path) -> None:
    graph = load_graph(project(tmp_path))
    physical, declaration = task_declaration(graph, "main.sales.orders")
    assert physical == next(o.physical for o in graph.outputs if o.name == "main.sales.orders")
    assert declaration.schema.comment == "orders"


def test_schema_commands_take_a_task_id(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = project(tmp_path)
    live = tmp_path / "live.json"
    live.write_text(
        json.dumps(
            TableSchema.from_dict(
                {
                    "columns": [
                        {"name": "id", "type": "bigint", "nullable": False},
                        {"name": "total", "type": "decimal(10,2)"},
                    ]
                }
            ).to_dict()
        )
    )
    task = ["main.sales.orders", "--project", str(root)]
    assert main(["schema", "diff", *task, "--live", str(live), "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["table"] == "main.sales.orders"
    assert "rename_column" in {change["kind"] for change in payload["changes"]}
    assert main(["schema", "plan", *task, "--live", str(live), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["target"] == "main.sales.orders"
    assert main(["schema", "maintain", *task, "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["target"] == "main.sales.orders"
    assert main(["schema", "diff", "main.sales.missing", "--project", str(root), "--live", str(live)]) != 0


def test_a_write_plans_evolution_against_the_task_schema(monkeypatch: pytest.MonkeyPatch) -> None:
    class Orders(MergeTable):
        keys = ("id",)
        comment = "orders"
        schema: ClassVar = {"id": "bigint", "amount": "double"}
        evolution: ClassVar = {"destructive": False}

    live = TableSchema.from_dict({"columns": [{"name": "id", "type": "bigint"}]})
    monkeypatch.setattr(bridge, "read_live", lambda *_: live)
    plan = bridge.plan_for_write(None, "main.s.orders", None, Orders.declaration.options)
    assert plan is not None
    assert [operation.kind for operation in plan.operations] == ["add_column", "set_table_comment"]
