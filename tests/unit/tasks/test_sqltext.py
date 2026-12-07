"""The SQL text reader finds table references and placeholders without a SQL parser."""

from __future__ import annotations

import pytest

from bricksmith.tasks.sqltext import opaque_sources, placeholders, substitute_placeholders, table_references


@pytest.mark.parametrize(
    ("sql", "expected"),
    [
        ("SELECT * FROM main.sales.orders", ("main.sales.orders",)),
        ("select a from orders o join `my cat`.s.customers c on o.id = c.id", ("orders", "my cat.s.customers")),
        ("SELECT * FROM a, b AS x, c y WHERE 1 = 1", ("a", "b", "c")),
        ("SELECT * FROM a -- FROM hidden\nWHERE b = 'FROM nope' /* JOIN gone */", ("a",)),
        ("WITH t AS (SELECT * FROM raw.s.base), u AS (SELECT * FROM t) SELECT * FROM u JOIN t", ("raw.s.base",)),
        ("SELECT * FROM (SELECT * FROM inner_t) s JOIN other ON s.k = other.k", ("inner_t", "other")),
        ("SELECT EXTRACT(YEAR FROM d), TRIM(BOTH ' ' FROM name) FROM t", ("t",)),
        ("SELECT * FROM t WHERE a IS DISTINCT FROM b", ("t",)),
        ("SELECT * FROM range(10) JOIN LATERAL (SELECT 1) ON true", ()),
        ("SELECT * FROM delta.`/mnt/path`", ()),
        ("SELECT a, b, c FROM t ORDER BY a", ("t",)),
        ("SELECT * FROM __dynamic__.orders", ()),
        ("SELECT * FROM x UNION ALL SELECT * FROM x", ("x",)),
        ("SELECT * FROM {{ref:orders}} JOIN real_t ON 1 = 1", ("real_t",)),
        ("not sql at all", ()),
    ],
)
def test_table_references(sql: str, expected: tuple[str, ...]) -> None:
    assert table_references(sql) == expected


def test_placeholders_and_substitution() -> None:
    sql = "SELECT * FROM {{ref:orders}} o JOIN {{ ref: main.sales.customers }} c ON 1 = 1 -- {{ref:orders}}"
    assert placeholders(sql) == ("orders", "main.sales.customers")
    resolved = substitute_placeholders(sql, lambda name: f"dev.{name}")
    assert "FROM dev.orders o JOIN dev.main.sales.customers c" in resolved
    assert substitute_placeholders("SELECT 1", lambda name: name) == "SELECT 1"


@pytest.mark.parametrize(
    ("sql", "expected"),
    [
        ("SELECT * FROM read_files('/Volumes/main/raw/x')", ("read_files(...)",)),
        ("SELECT * FROM IDENTIFIER(:name)", ("IDENTIFIER(...)",)),
        ("SELECT * FROM serve.panels.t, read_files('/v') JOIN range(3) ON true", ("read_files(...)", "range(...)")),
        ("SELECT * FROM TABLE(my_fn()) JOIN STREAM(raw.s.events) ON true", ("TABLE(...)", "STREAM(...)")),
        ("SELECT * FROM delta.`/mnt/path`", ("delta./mnt/path",)),
        ("SELECT * FROM __dynamic__.orders", ("__dynamic__.orders",)),
        ("SELECT * FROM (VALUES (1), (2)) v JOIN LATERAL (SELECT 1) ON true", ()),
        ("SELECT EXTRACT(YEAR FROM d) FROM main.sales.orders -- FROM read_files('x')", ()),
        ("SELECT * FROM {{ref:orders}}", ()),
    ],
)
def test_opaque_sources(sql: str, expected: tuple[str, ...]) -> None:
    assert opaque_sources(sql) == expected
