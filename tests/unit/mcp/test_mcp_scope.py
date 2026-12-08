"""The execution slice of the MCP server: row filters per table, a missing selection, and the fail-closed query."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.errors import ConfigError, ValidationError
from bricksmith.mcp.scope import Scope, plain_column, plain_table
from bricksmith.mcp.server import Server
from bricksmith.mcp.tools import ArgumentError, Tool
from bricksmith.mcp.workspace import Workspace, workspace_tools

if TYPE_CHECKING:
    from pathlib import Path

PROJECT = """
[project]
name = "shop"

[targets.dev]
schema_prefix = "dev_"

[slice]
dimension = "region"

[slice.tables]
"shop.orders" = "region_code"

[slice.defaults]
dev = "north"

[slice.sets]
pilot = ["north", "south"]
"""


def project(tmp_path: Path, text: str = PROJECT) -> Path:
    (tmp_path / "bricksmith.toml").write_text(text, encoding="utf-8")
    return tmp_path


def scope(tmp_path: Path, selection: str | None = None, target: str | None = "dev", text: str = PROJECT) -> Scope:
    return Scope(project(tmp_path, text), selection, target=target, environ={}, aliases=lambda _: ())


def test_a_declared_table_is_read_inside_the_slice(tmp_path: Path) -> None:
    chosen = scope(tmp_path, "@pilot")
    assert chosen.label() == "region=north,south"
    assert chosen.source("shop.orders") == ("(SELECT * FROM `shop`.`orders` WHERE `region_code` IN ('north', 'south'))")


def test_a_table_the_slice_does_not_declare_is_read_whole(tmp_path: Path) -> None:
    assert scope(tmp_path, "north").source("shop.items") == "`shop`.`items`"


def test_all_selects_every_row(tmp_path: Path) -> None:
    chosen = scope(tmp_path, "all")
    assert chosen.source("shop.orders") == "`shop`.`orders`"
    chosen.refuse("SELECT * FROM shop.orders")


def test_the_target_default_applies_when_nothing_is_selected(tmp_path: Path) -> None:
    assert scope(tmp_path).label() == "region=north"


def test_a_declared_slice_with_no_selection_or_default_fails_instead_of_reading_everything(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="no default"):
        scope(tmp_path, target="prod").source("shop.orders")


def test_a_project_without_a_slice_reads_whole_and_has_no_label(tmp_path: Path) -> None:
    plain = scope(tmp_path, text='[project]\nname = "shop"\n')
    assert plain.label() is None
    assert plain.source("shop.orders") == "`shop`.`orders`"


def test_another_name_of_the_table_finds_its_slice_column(tmp_path: Path) -> None:
    chosen = Scope(project(tmp_path), "north", target="dev", environ={}, aliases=lambda _: ("shop.orders",))
    assert "`region_code` IN ('north')" in chosen.source("lake_dev.shop.orders")


def test_slice_values_are_escaped(tmp_path: Path) -> None:
    assert "'o\\'x'" in scope(tmp_path, "o'x").source("shop.orders")


def test_free_sql_naming_a_sliced_table_is_refused(tmp_path: Path) -> None:
    chosen = scope(tmp_path, "north")
    for sql in ("SELECT * FROM shop.orders", "SELECT * FROM `shop`.`orders` o", "select 1 from SHOP.ORDERS"):
        with pytest.raises(ValidationError, match="table_profile"):
            chosen.refuse(sql)
    chosen.refuse("SELECT * FROM shop.items")
    chosen.refuse("SELECT * FROM shop.orders_archive")


def test_names_are_plain_identifiers() -> None:
    assert plain_table("a.b.c") == "a.b.c"
    assert plain_column("region_code") == "region_code"
    for bad in ("a b", "a;b", "a.b.c.d", "`a`"):
        with pytest.raises(ValidationError):
            plain_table(bad)
    with pytest.raises(ValidationError):
        plain_column("a.b")


def test_query_under_a_slice_refuses_before_the_runner(tmp_path: Path) -> None:
    statements: list[str] = []

    def runner(_client: object, _warehouse: str) -> Any:  # noqa: ANN401
        return lambda statement: statements.append(statement) or []

    space = Workspace(lambda: "client", "wh", runner=runner, scope=scope(tmp_path, "north"))
    server = Server(workspace_tools(space))
    request = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
               "params": {"name": "query", "arguments": {"sql": "SELECT * FROM shop.orders"}}}  # fmt: skip
    reply = server.handle(request)
    assert reply is not None
    assert reply["result"]["isError"] is True
    assert "declared under [slice]" in reply["result"]["content"][0]["text"]
    assert statements == []


def test_a_write_tool_is_not_read_only_and_booleans_are_checked() -> None:
    tool = Tool("t", "d", {"apply": {"type": "boolean"}, "n": {"type": "integer"}}, lambda _: {}, writes=True)
    notes = tool.describe()["annotations"]
    assert notes["readOnlyHint"] is False
    assert notes["destructiveHint"] is False
    assert tool.check({"apply": True}) == {"apply": True}
    with pytest.raises(ArgumentError):
        tool.check({"apply": "yes"})
    with pytest.raises(ArgumentError):
        tool.check({"n": True})


def test_the_default_aliases_come_from_the_project_graph_and_survive_a_project_without_tasks(tmp_path: Path) -> None:
    chosen = Scope(project(tmp_path), "north", target="dev", environ={})
    assert chosen.column("shop.orders") == "region_code"
    assert chosen.column("lake.shop.other") is None
    chosen.refuse("SELECT * FROM shop.items")
