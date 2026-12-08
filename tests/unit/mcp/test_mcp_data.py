"""Profile, compare and export with a fake runner and a fake volume: the slice filter, the preview and no overwrite."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.mcp.data import TableTools, table_tools
from bricksmith.mcp.scope import Scope
from bricksmith.mcp.server import Server
from bricksmith.mcp.workspace import Workspace

if TYPE_CHECKING:
    from pathlib import Path

PROJECT = """
[project]
name = "shop"

[slice]
dimension = "region"

[slice.tables]
"lake.shop.orders" = "region_code"

[slice.sets]
pilot = ["north", "south"]
"""
DESCRIBE = [
    {"col_name": "id", "data_type": "bigint"},
    {"col_name": "region_code", "data_type": "string"},
    {"col_name": "tags", "data_type": "array<string>"},
    {"col_name": "", "data_type": ""},
    {"col_name": "# Detailed", "data_type": ""},
]


class Warehouse:
    """A runner that records statements and answers DESCRIBE and the aggregates from canned rows."""

    def __init__(self, answers: dict[str, list[dict[str, Any]]] | None = None) -> None:
        self.answers = answers or {}
        self.statements: list[str] = []

    def __call__(self, _client: object, _warehouse: str) -> Any:  # noqa: ANN401
        def run(statement: str) -> list[dict[str, Any]]:
            self.statements.append(statement)
            if statement.startswith("DESCRIBE"):
                return DESCRIBE
            for fragment, rows in self.answers.items():
                if fragment in statement:
                    return rows
            return []

        return run


class Volume:
    """An in-memory volume that, like the Files API, refuses an overwrite it was not asked for."""

    def __init__(self, files: dict[str, bytes] | None = None) -> None:
        self.files = files or {}

    def exists(self, path: str) -> bool:
        return path in self.files

    def write(self, path: str, data: bytes, *, overwrite: bool) -> None:
        if path in self.files and not overwrite:
            msg = "exists"
            raise FileExistsError(msg)
        self.files[path] = data


def server(tmp_path: Path, warehouse: Warehouse, volume: Volume, selection: str | None = "@pilot") -> Server:
    (tmp_path / "bricksmith.toml").write_text(PROJECT, encoding="utf-8")
    scope = Scope(tmp_path, selection, environ={}, aliases=lambda _: ())
    space = Workspace(lambda: "client", "wh", runner=warehouse, scope=scope)
    return Server(table_tools(TableTools(space, scope, volumes=lambda _: volume)))  # pyright: ignore[reportArgumentType]


def call(srv: Server, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    reply = srv.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                        "params": {"name": name, "arguments": arguments}})  # fmt: skip
    assert reply is not None
    return reply["result"]


def test_profile_reads_the_sliced_rows_and_reports_the_slice(tmp_path: Path) -> None:
    row = {"n_rows": "10", "c0_nulls": "0", "c0_distinct": "10", "c0_min": "1", "c0_max": "10",
           "c1_nulls": "2", "c1_distinct": "2", "c1_min": "north", "c1_max": "south", "c2_nulls": "5"}  # fmt: skip
    warehouse = Warehouse({"approx_count_distinct": [row]})
    data = call(server(tmp_path, warehouse, Volume()), "table_profile", {"table": "lake.shop.orders"})[
        "structuredContent"
    ]
    assert data["slice"] == "region=north,south"
    assert data["rows"] == 10
    by_name = {c["name"]: c for c in data["columns"]}
    assert by_name["region_code"]["null_fraction"] == 0.2
    assert by_name["tags"]["distinct"] is None
    assert by_name["id"]["max"] == "10"
    assert "WHERE `region_code` IN ('north', 'south')" in warehouse.statements[-1]
    assert "c2_distinct" not in warehouse.statements[-1]


def test_profile_of_an_unsliced_table_is_unfiltered_and_a_missing_column_is_refused(tmp_path: Path) -> None:
    warehouse = Warehouse({"COUNT(*) AS n_rows": [{"n_rows": "0", "c0_nulls": "0"}]})
    srv = server(tmp_path, warehouse, Volume())
    ok = call(srv, "table_profile", {"table": "lake.shop.items", "columns": "id"})
    assert ok["structuredContent"]["columns"][0]["null_fraction"] is None
    assert "WHERE" not in warehouse.statements[-1]
    bad = call(srv, "table_profile", {"table": "lake.shop.items", "columns": "nope"})
    assert bad["isError"] is True
    assert "no column nope" in bad["content"][0]["text"]


def test_compare_counts_both_sides_and_filters_each_table(tmp_path: Path) -> None:
    warehouse = Warehouse({
        "COUNT(*) AS n FROM (SELECT": [{"n": "4"}],
        "COUNT(*) AS n FROM `lake`.`shop`.`orders_v2`": [{"n": "5"}],
        "AS only_left": [{"only_left": "1", "only_right": "2", "matched": "3", "d0": "2", "d1": "0"}],
        "LIMIT 10": [{"id": "7"}],
    })  # fmt: skip
    args = {"left": "lake.shop.orders", "right": "lake.shop.orders_v2", "keys": "id"}
    data = call(server(tmp_path, warehouse, Volume()), "table_compare", args)["structuredContent"]
    assert data["rows"] == {"left": 4, "right": 5}
    assert (data["only_left"], data["only_right"], data["matched"]) == (1, 2, 3)
    assert data["differing"] == {"region_code": 2, "tags": 0}
    assert data["sample_differing_keys"] == [{"id": "7"}]
    joined = next(s for s in warehouse.statements if "FULL OUTER JOIN" in s)
    assert "WHERE `region_code` IN ('north', 'south')" in joined
    assert "l.`id` <=> r.`id`" in joined


def test_compare_refuses_a_key_missing_from_a_table(tmp_path: Path) -> None:
    result = call(server(tmp_path, Warehouse(), Volume()), "table_compare",
                  {"left": "a.b.c", "right": "a.b.d", "keys": "missing"})  # fmt: skip
    assert result["isError"] is True
    assert "key missing" in result["content"][0]["text"]


def test_export_previews_by_default_and_writes_nothing(tmp_path: Path) -> None:
    volume = Volume()
    warehouse = Warehouse({"LIMIT 10000": [{"id": "1", "region_code": "north"}]})
    args = {"table": "lake.shop.orders", "volume": "lake.out.exports", "path": "a/orders.csv"}
    data = call(server(tmp_path, warehouse, volume), "table_export", args)["structuredContent"]
    assert data["applied"] is False
    assert data["path"] == "/Volumes/lake/out/exports/a/orders.csv"
    assert (data["rows"], data["exists"], data["truncated"]) == (1, False, False)
    assert volume.files == {}
    assert "IN ('north', 'south')" in warehouse.statements[-1]


def test_export_with_apply_adds_a_new_file_and_refuses_an_existing_one(tmp_path: Path) -> None:
    volume = Volume()
    warehouse = Warehouse({"LIMIT 2": [{"id": "1", "region_code": None}, {"id": "2", "region_code": "a,b"}]})
    srv = server(tmp_path, warehouse, volume)
    args = {"table": "lake.shop.orders", "volume": "lake.out.exports", "path": "orders.csv", "limit": 2, "apply": True}
    first = call(srv, "table_export", args)["structuredContent"]
    assert first["applied"] is True
    assert first["truncated"] is True
    path = "/Volumes/lake/out/exports/orders.csv"
    assert volume.files[path] == b'id,region_code\n1,\n2,"a,b"\n'
    again = call(srv, "table_export", args)
    assert again["isError"] is True
    assert "never overwrites" in again["content"][0]["text"]
    assert volume.files[path] == b'id,region_code\n1,\n2,"a,b"\n'


@pytest.mark.parametrize(
    "extra",
    [{"path": "orders.txt"}, {"path": "../x.csv"}, {"limit": 0}, {"limit": 100_001}, {"volume": "only.two"}],
)
def test_export_refuses_a_bad_target_before_reading_rows(tmp_path: Path, extra: dict[str, Any]) -> None:
    warehouse = Warehouse()
    args = {"table": "lake.shop.orders", "volume": "lake.out.exports", "path": "orders.csv", "apply": True, **extra}
    result = call(server(tmp_path, warehouse, Volume()), "table_export", args)
    assert result["isError"] is True
    assert not any(s.startswith("SELECT * FROM") for s in warehouse.statements)


def test_a_declared_slice_without_a_selection_stops_every_table_tool(tmp_path: Path) -> None:
    srv = server(tmp_path, Warehouse(), Volume(), selection=None)
    for name, args in (
        ("table_profile", {"table": "lake.shop.orders"}),
        ("table_compare", {"left": "a.b.c", "right": "a.b.d", "keys": "id"}),
        ("table_export", {"table": "lake.shop.orders", "volume": "a.b.c", "path": "x.csv"}),
    ):
        result = call(srv, name, args)
        assert result["isError"] is True
        assert "slice" in result["content"][0]["text"]


def test_only_the_export_is_marked_as_writing() -> None:
    space = Workspace(lambda: "client", "wh")
    tools = table_tools(TableTools(space, Scope(".", environ={})))
    notes = {t.name: t.describe()["annotations"] for t in tools}
    assert [n for n, a in notes.items() if not a["readOnlyHint"]] == ["table_export"]
    assert all(a["destructiveHint"] is False for a in notes.values())
