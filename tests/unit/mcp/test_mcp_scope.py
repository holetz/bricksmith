"""The execution slice of the MCP server: row filters per table, a missing selection, and the fail-closed query."""

from __future__ import annotations

import random
import re
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.errors import ConfigError, ValidationError
from bricksmith.mcp.scope import Scope, _lex, plain_column, plain_table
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


QUALIFIED = PROJECT.replace('"shop.orders" = "region_code"', '"main.shop.orders" = "region_code"')


def test_a_sliced_table_named_in_another_case_or_qualification_is_read_inside_the_slice(tmp_path: Path) -> None:
    chosen = scope(tmp_path, "north", text=QUALIFIED)
    for name in ("main.shop.orders", "MAIN.shop.orders", "Main.Shop.Orders", "shop.orders", "SHOP.ORDERS", "orders"):
        assert "WHERE `region_code` IN ('north')" in chosen.source(name), name
    for name in ("main.shop.items", "other.orders", "main.other.orders", "shop.orders_archive"):
        assert "WHERE" not in chosen.source(name), name


def test_a_fully_qualified_name_reaches_a_table_declared_partly_qualified(tmp_path: Path) -> None:
    chosen = scope(tmp_path, "north")
    assert "WHERE `region_code` IN ('north')" in chosen.source("lake.SHOP.Orders")
    assert "WHERE" not in chosen.source("lake.other.orders")


def test_a_name_matching_sliced_tables_with_different_columns_is_refused(tmp_path: Path) -> None:
    two = '"a.shop.orders" = "region_code"\n"b.shop.orders" = "zone"'
    text = QUALIFIED.replace('"main.shop.orders" = "region_code"', two)
    chosen = scope(tmp_path, "north", text=text)
    with pytest.raises(ValidationError, match="ambiguous"):
        chosen.source("shop.orders")
    assert "`zone`" in chosen.source("B.shop.orders")


def test_free_sql_naming_a_sliced_table_with_spacing_comments_or_partial_qualification_is_refused(
    tmp_path: Path,
) -> None:
    chosen = scope(tmp_path, "north", text=QUALIFIED)
    for sql in (
        "SELECT * FROM main.shop.orders",
        "SELECT * FROM main . shop . orders",
        "SELECT * FROM main./**/shop.orders",
        "SELECT * FROM main.-- note\nshop.orders",
        "SELECT * FROM `main` . `shop` . `orders`",
        'SELECT * FROM "main"."shop"."orders"',
        "SELECT * FROM shop.orders",
        "SELECT * FROM Orders",
        "SELECT orders.region_code FROM t",
    ):
        with pytest.raises(ValidationError, match="table_profile"):
            chosen.refuse(sql)
    for sql in ("SELECT * FROM main.shop.items", "SELECT * FROM other.orders", "SELECT * FROM shop.orders_archive"):
        chosen.refuse(sql)


def test_a_comment_marker_inside_a_string_literal_never_hides_a_sliced_table(tmp_path: Path) -> None:
    chosen = scope(tmp_path, "north", text=QUALIFIED)
    for sql in (
        "SELECT '--', * FROM main.shop.orders",
        "SELECT '/*', x FROM main.shop.orders WHERE c='*/'",
        'SELECT "--", * FROM main.shop.orders',
        "SELECT '--' AS a, * FROM main . shop . orders",
        'SELECT "a"main.shop.orders',
    ):
        with pytest.raises(ValidationError, match="table_profile"):
            chosen.refuse(sql)


def test_a_sliced_table_behind_a_literal_comment_marker_or_identifier_is_refused(tmp_path: Path) -> None:
    chosen = scope(tmp_path, "north", text=QUALIFIED)
    for sql in (
        "SELECT '/*' AS x, t.* FROM main/**/.shop.orders t",
        "SELECT * FROM IDENTIFIER('main.shop.ord' || 'ers')",
        "SELECT '--' AS x, t.* FROM main/**/.shop.orders t",
        'SELECT "/*" AS x, t.* FROM main/**/.shop.orders t -- */',
        "SELECT 'a\\'/*' AS x, t.* FROM main.shop.orders t",
        "SELECT r'\\' AS x, t.* FROM main.shop.orders t",
    ):
        with pytest.raises(ValidationError, match="query refused"):
            chosen.refuse(sql)


def test_a_dynamic_or_path_relation_is_refused_whatever_it_names(tmp_path: Path) -> None:
    chosen = scope(tmp_path, "north", text=QUALIFIED)
    for sql in (
        "SELECT * FROM IDENTIFIER('main.shop.items')",
        "SELECT * FROM identifier (:t)",
        "SELECT * FROM table_changes('a.b.c', 0)",
        "SELECT * FROM read_files('/Volumes/a/b/c')",
        "SELECT * FROM READ_KAFKA(bootstrapServers => 'h')",
        "SELECT * FROM parquet.`/mnt/data/x`",
        "SELECT * FROM delta.`s3://bucket/x` t",
        "SELECT * FROM t JOIN json.`/x` j ON t.a = j.a",
        "SELECT * FROM main.other.a.b",
        "SELECT * FROM 'main.shop.items'",
        "SELECT * FROM t, -1",
    ):
        with pytest.raises(ValidationError, match="query refused"):
            chosen.refuse(sql)


def test_plain_relations_and_from_inside_expressions_stay_accepted(tmp_path: Path) -> None:
    chosen = scope(tmp_path, "north", text=QUALIFIED)
    for sql in (
        "SELECT * FROM main.shop.items",
        "SELECT * FROM `main`.`shop`.`items` i JOIN other.orders o ON i.id = o.id, lake.x.y",
        "SELECT * FROM range(10)",
        "SELECT * FROM (SELECT 1 AS a) q LEFT JOIN LATERAL (SELECT 2) z",
        "SELECT EXTRACT(YEAR FROM ts), TRIM(BOTH 'x' FROM s), SUBSTRING(s FROM 2) FROM main.shop.items",
        "SELECT * FROM main.shop.items WHERE a IS DISTINCT FROM 'x'",
        "SELECT * FROM main.shop.items WHERE EXISTS (SELECT 1 FROM other.orders)",
        "SELECT 'it''s', 1.5e-3 FROM t",
        "SELECT identifier FROM t",
    ):
        chosen.refuse(sql)


def test_a_qualified_dynamic_function_is_refused_by_its_last_name_part(tmp_path: Path) -> None:
    chosen = scope(tmp_path, "north", text=QUALIFIED)
    for sql in (
        "SELECT * FROM system.builtin.read_files('/Volumes/x')",
        "SELECT * FROM builtin.read_files('/Volumes/x')",
        "SELECT * FROM system.builtin.table_changes('main.shop.ord' || 'ers', 1)",
        "SELECT * FROM system . builtin . READ_FILES ('/Volumes/x')",
        "SELECT * FROM system.builtin./**/cloud_files('/x', 'json')",
        "SELECT * FROM `system`.`builtin`.`read_files`('/Volumes/x')",
        "SELECT * FROM `system.builtin.read_files`('/Volumes/x')",
        "SELECT * FROM a.b.identifier('main.shop.items')",
    ):
        with pytest.raises(ValidationError, match="dynamically or by path"):
            chosen.refuse(sql)


def test_execute_in_data_or_a_comment_and_a_json_path_field_stay_accepted(tmp_path: Path) -> None:
    chosen = scope(tmp_path, "north", text=QUALIFIED)
    for sql in (
        "SELECT * FROM shop.items WHERE status = 'execute'",
        "SELECT * FROM shop.items -- do not execute twice",
        "SELECT * FROM shop.items /* execute */",
        'SELECT * FROM shop.items WHERE status = "execute immediate"',
        "SELECT `execute` FROM shop.items",
        "SELECT x:from, x:a FROM shop.items",
        "SELECT x:join, x:where FROM shop.items WHERE x:from = 1",
        "SELECT t.execute FROM shop.items t",
    ):
        chosen.refuse(sql)


def test_execute_as_a_keyword_and_a_name_in_data_still_refuse(tmp_path: Path) -> None:
    chosen = scope(tmp_path, "north", text=QUALIFIED)
    for sql in (
        "EXECUTE IMMEDIATE 'SELECT 1'",
        "SELECT 1 FROM t WHERE x = (execute immediate 'SELECT 1')",
        "SELECT * FROM shop.items WHERE s = 'read_files('",
        "SELECT * FROM shop.items WHERE s = 'main.shop.orders' -- execute",
        "SELECT x: FROM 'main.shop.items'",
        "SELECT x : from , FROM shop.items",
    ):
        with pytest.raises(ValidationError, match="query refused"):
            chosen.refuse(sql)


def test_unterminated_text_is_refused_under_a_slice(tmp_path: Path) -> None:
    chosen = scope(tmp_path, "north", text=QUALIFIED)
    for sql in ("SELECT 'a FROM t", "SELECT 1 /* FROM t", "SELECT `a FROM t"):
        with pytest.raises(ValidationError, match="query refused"):
            chosen.refuse(sql)


def test_a_name_in_a_literal_comment_or_quoted_identifier_still_refuses(tmp_path: Path) -> None:
    chosen = scope(tmp_path, "north", text=QUALIFIED)
    for sql in (
        "SELECT 'main.shop.orders' AS t",
        "SELECT 1 -- shop.orders\n",
        "SELECT 1 /* orders */",
        "SELECT * FROM `main.shop.orders`",
        "SELECT * FROM `my-cat`.`shop`.orders x JOIN `main`.shop.`orders` y ON x.a = y.a",
    ):
        with pytest.raises(ValidationError, match="table_profile"):
            chosen.refuse(sql)


HYPHENATED = PROJECT.replace('"shop.orders" = "region_code"', '"my-cat.shop.orders" = "region_code"')


def test_an_unquoted_hyphenated_name_of_a_sliced_table_is_refused(tmp_path: Path) -> None:
    chosen = scope(tmp_path, "north", text=HYPHENATED)
    for sql in (
        "SELECT * FROM my-cat.shop.orders",
        "SELECT * FROM my-cat . shop . orders t",
        "SELECT 1 FROM t WHERE x IN (SELECT a FROM MY-CAT.shop.orders)",
        "SELECT * FROM `my-cat`.shop.orders",
    ):
        with pytest.raises(ValidationError, match="table_profile"):
            chosen.refuse(sql)


def test_a_word_glued_to_a_sliced_name_by_a_hyphen_never_hides_it(tmp_path: Path) -> None:
    chosen = scope(tmp_path, "north", text=HYPHENATED)
    for sql in (
        "SELECT * FROM my-cat.shop.orders-x",
        "SELECT * FROM x-my-cat.shop.orders",
        "SELECT my-cat.shop.orders-1 FROM t",
    ):
        with pytest.raises(ValidationError, match="table_profile"):
            chosen.refuse(sql)


# The refusal of main before the lexer, copied verbatim as the oracle: whatever it refuses must stay refused.
_MAIN_COMMENT = re.compile(r"/\*.*?\*/|--[^\n]*", re.DOTALL)
_MAIN_DOT = re.compile(r"\s*\.\s*")
_MAIN_CHAINS = (re.compile(r"(?<![\w.])\w+(?:\.\w+)*"), re.compile(r"(?<![\w.-])[\w-]+(?:\.[\w-]+)*"))


def _main_names(statement: str, keys: tuple[str, ...]) -> set[str]:
    def parts(name: str) -> tuple[str, ...]:
        return tuple(name.casefold().split("."))

    def matches(left: tuple[str, ...], right: tuple[str, ...]) -> bool:
        size = min(len(left), len(right))
        return left[-size:] == right[-size:]

    readings = tuple(
        _MAIN_DOT.sub(".", text.replace("`", mark).replace('"', mark)).casefold()
        for text in (statement, _MAIN_COMMENT.sub(" ", statement))
        for mark in ("", " ")
    )
    chains = {parts(chain) for text in readings for pattern in _MAIN_CHAINS for chain in pattern.findall(text)}
    references = {chain[:end] for chain in chains for end in range(1, len(chain) + 1)}
    plain = statement.replace("`", "").casefold()
    return {
        key
        for key in keys
        if any(matches(reference, parts(key)) for reference in references)
        or re.search(rf"(?<![\w.]){re.escape(key.casefold())}(?![\w.])", plain)
    }


_PIECES = (
    "SELECT", "*", "FROM", "JOIN", "t", "x", "1", ",", ".", " . ", "-", "(", ")", "'", '"', "`", "--", "/*", "*/",
    "\n", " ", "", "AS", "IDENTIFIER", "WHERE", "my-cat", "main", "shop", "orders", "orders-x", "x-my", "Orders",
)  # fmt: skip


@pytest.mark.parametrize(("text", "key"), [(QUALIFIED, "main.shop.orders"), (HYPHENATED, "my-cat.shop.orders")])
def test_every_statement_main_refuses_is_still_refused(tmp_path: Path, text: str, key: str) -> None:
    chosen = scope(tmp_path, "north", text=text)
    draw = random.Random(489)  # noqa: S311 - a fixed corpus, not a secret
    glued = (f"{key}-x", f"x-{key}", f"x-{key}-1", f"{key.upper()}-y", key.replace(".", " . "), key)
    refused = 0
    for _ in range(3000):
        pieces = [draw.choice(_PIECES + glued) for _ in range(draw.randint(1, 9))]
        sql = draw.choice(("", " ")).join(pieces)
        if not _main_names(sql, (key,)):
            continue
        refused += 1
        with pytest.raises(ValidationError, match="query refused"):
            chosen.refuse(sql)
    assert refused > 500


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


def test_a_line_comment_read_two_ways_is_refused_under_a_slice(tmp_path: Path) -> None:
    # Spark ends a line comment at \r or \n, continued over a backslash-newline; the first \n is the other reading.
    chosen = scope(tmp_path, "north", text=QUALIFIED)
    for sql in (
        "SELECT 1 -- c\rEXECUTE IMMEDIATE 'SELECT 1'",
        "SELECT * FROM shop.items -- c\\\nWHERE 1 = 1",
    ):
        with pytest.raises(ValidationError, match="a line comment read two ways"):
            chosen.refuse(sql)


def test_a_line_comment_both_readings_agree_on_stays_accepted(tmp_path: Path) -> None:
    chosen = scope(tmp_path, "north", text=QUALIFIED)
    for sql in (
        "SELECT * FROM shop.items -- c\r\nWHERE 1 = 1",
        "SELECT * FROM shop.items -- c\\\r\nWHERE 1 = 1",
        "SELECT * FROM shop.items -- a \\ b\n",
        "SELECT 1 -- c\r",
    ):
        chosen.refuse(sql)


@pytest.mark.parametrize(
    ("sql", "kinds"),
    [
        ("/* a /* b */ c */ x", [("comment", " a /* b */ c "), ("word", "x")]),
        ("/* a /*+ b */ x", [("comment", " a /*+ b "), ("word", "x")]),
        ("/*/ x */ y", [("comment", "/ x "), ("word", "y")]),
        ("/**/ x", [("comment", ""), ("word", "x")]),
    ],
)
def test_the_scope_lexer_ends_a_block_comment_as_the_spark_lexer_does(sql: str, kinds: list[tuple[str, str]]) -> None:
    # BRACKETED_COMMENT nests, except that a /*+ never opens a level; one helper serves the guard and the lexer.
    assert [(token.kind, token.value) for token in _lex(sql)] == kinds


def test_the_scope_lexer_refuses_an_unterminated_nested_comment_when_strict() -> None:
    with pytest.raises(ValidationError, match="an unterminated block comment"):
        _lex("/* a /* b */ c")
    assert [token.kind for token in _lex("/* a /* b */ c", strict=False)] == ["comment"]
