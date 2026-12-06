"""Column codemod: scoped, whole-identifier rewrites of renamed columns, with ambiguous files left alone."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from bricksmith.evolution.codemod import apply_codemod
from bricksmith.evolution.column_codemod import plan_column_codemod, rewrite_columns
from bricksmith.evolution.column_rename import parse_column_rename_map

if TYPE_CHECKING:
    from pathlib import Path

    import pytest

MAP = parse_column_rename_map(
    {
        "tables": {
            "c.s.orders": {"cust_no": "customer_id", "addr.zip": "postal_code"},
            "c.s.lines": {},
        },
        "rehearsal_schema": "c.scratch",
    }
)


def test_rewrite_is_whole_identifier_single_pass_and_case_sensitive() -> None:
    text = "select o.cust_no, `cust_no`, cust_no_old, CUST_NO, addr.zip, zip from orders o"
    out, count = rewrite_columns(text, {"cust_no": "customer_id", "addr.zip": "addr.postal_code"})
    assert out == "select o.customer_id, `customer_id`, cust_no_old, CUST_NO, addr.postal_code, zip from orders o"
    assert count == 3
    assert rewrite_columns("a b", {"a": "b", "b": "c"}) == ("b c", 2)
    assert rewrite_columns("x", {}) == ("x", 0)


def test_only_files_that_name_a_renamed_table_are_rewritten(tmp_path: Path) -> None:
    (tmp_path / "task.py").write_text('SOURCE = "c.s.orders"\nKEYS = ("cust_no",)\n', "utf-8")
    (tmp_path / "query.sql").write_text("select cust_no from `s`.`orders`\n", "utf-8")
    (tmp_path / "other.py").write_text('KEYS = ("cust_no",)  # c.s.customers\n', "utf-8")
    (tmp_path / "longer.md").write_text("orders_archive.cust_no\n", "utf-8")
    (tmp_path / "renames.toml").write_text('[tables."c.s.orders"]\ncust_no = "customer_id"\n', "utf-8")
    plan = plan_column_codemod(tmp_path, MAP, exclude=[tmp_path / "renames.toml"])
    assert [e.relative for e in plan.plan.edits] == ["query.sql", "task.py"]
    assert plan.to_dict()["references"] == 2
    assert (tmp_path / "task.py").read_text("utf-8").count("cust_no") == 1
    assert apply_codemod(plan.plan) == ("query.sql", "task.py")
    assert (tmp_path / "task.py").read_text("utf-8") == 'SOURCE = "c.s.orders"\nKEYS = ("customer_id",)\n'
    assert (tmp_path / "other.py").read_text("utf-8") == 'KEYS = ("cust_no",)  # c.s.customers\n'
    assert "cust_no" in (tmp_path / "renames.toml").read_text("utf-8")


def test_nested_fields_follow_a_renamed_parent_and_a_registry_file_is_in_scope(tmp_path: Path) -> None:
    rename = parse_column_rename_map(
        {"tables": {"c.s.orders": {"addr": "address", "addr.zip": "postal"}}, "rehearsal_schema": "c.x"}
    )
    registry = tmp_path / "registry" / "columns.toml"
    registry.parent.mkdir()
    registry.write_text('[tables."c.s.orders".columns.addr]\ndescription = "addr.zip is the postal code"\n', "utf-8")
    plan = plan_column_codemod(tmp_path, rename)
    assert apply_codemod(plan.plan) == ("registry/columns.toml",)
    assert registry.read_text("utf-8") == (
        '[tables."c.s.orders".columns.address]\ndescription = "address.postal is the postal code"\n'
    )


def test_a_file_naming_two_tables_with_different_renames_of_one_column_is_ambiguous(tmp_path: Path) -> None:
    rename = parse_column_rename_map(
        {
            "tables": {"c.s.orders": {"cust_no": "customer_id"}, "c.s.lines": {"cust_no": "customer_no"}},
            "rehearsal_schema": "c.x",
        }
    )
    (tmp_path / "join.sql").write_text("select cust_no from orders join lines using (cust_no)\n", "utf-8")
    (tmp_path / "both.md").write_text("orders and lines, no column here\n", "utf-8")
    plan = plan_column_codemod(tmp_path, rename)
    assert plan.plan.edits == ()
    assert [a.to_dict() for a in plan.ambiguous] == [
        {"path": "join.sql", "column": "cust_no", "targets": ["customer_id", "customer_no"]}
    ]
    assert plan.to_text().startswith("ambiguous, left as is: join.sql: cust_no -> customer_id or customer_no\n")


def test_binary_and_skipped_directories_are_ignored(tmp_path: Path) -> None:
    (tmp_path / ".venv").mkdir()
    (tmp_path / ".venv" / "x.py").write_text("orders.cust_no\n", "utf-8")
    (tmp_path / "bad.py").write_bytes(b"\xff\xfe orders cust_no")
    plan = plan_column_codemod(tmp_path, MAP)
    assert plan.plan.edits == ()


def test_rename_codemod_command_previews_then_writes_and_skips_the_map(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from bricksmith.cli.main import main  # noqa: PLC0415

    path = tmp_path / "renames.toml"
    path.write_text('rehearsal_schema = "c.x"\n[tables."c.s.orders"]\ncust_no = "customer_id"\n', "utf-8")
    (tmp_path / "renames.journal.json").write_text('{"note": "orders cust_no"}\n', "utf-8")
    task = tmp_path / "task.py"
    task.write_text('SOURCE = "c.s.orders"\nKEY = "cust_no"\n', "utf-8")
    assert main(["schema", "rename-codemod", str(path), "--root", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert '+KEY = "customer_id"' in out
    assert "preview only" in out
    assert "cust_no" in task.read_text("utf-8")
    assert main(["schema", "rename-codemod", str(path), "--root", str(tmp_path), "--apply", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["written"] == ["task.py"]
    assert task.read_text("utf-8") == 'SOURCE = "c.s.orders"\nKEY = "customer_id"\n'
    assert "cust_no" in path.read_text("utf-8")
