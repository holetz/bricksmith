"""The consumption reader passes only what it fully accounts for; the tokenizer follows the documented lexical rules.

Lexical rules: Databricks SQL ``STRING`` type, Literals (backslash escapes, ``r`` raw literals, chained literals)
and the ``UNCLOSED_BRACKETED_COMMENT`` error condition; nesting of bracketed comments is not documented, so it is
not verified.
"""

from __future__ import annotations

import pytest

from bricksmith.consumption import Consumer, KindConfig, analyze_sql, check_consumer
from bricksmith.tasks.sqltext import table_references

SCOPES = KindConfig(scopes=("main.ok",))


def _verdict(sql: str) -> str:
    return check_consumer(Consumer("d", "dashboard", queries=(("q", sql),)), SCOPES).verdict


def _unresolved(sql: str) -> str:
    return " | ".join(analyze_sql(sql).unresolved)


#: The warehouse reads ``main.raw.secret`` in each: the reader must too.
LEXICAL_HOLES = (
    "SELECT '\\'' AS a, b FROM main.raw.secret --' FROM main.ok.t",
    'SELECT "\\"" AS a, b FROM main.raw.secret --" FROM main.ok.t',
    "SELECT a /* /* */ FROM main.ok.t -- */ FROM main.raw.secret",
)


@pytest.mark.parametrize("sql", LEXICAL_HOLES)
def test_a_read_hidden_by_a_lexical_disagreement_is_failed(sql: str) -> None:
    assert _verdict(sql) == "failed"


def test_escapes_raw_literals_and_chained_literals_follow_the_documentation() -> None:
    assert table_references("SELECT 'it\\'s' AS a FROM main.ok.t") == ("main.ok.t",)
    assert table_references("SELECT r'\\' AS a FROM main.ok.t --'") == ("main.ok.t",)
    assert table_references("SELECT 'a\\\\' AS a FROM main.ok.t") == ("main.ok.t",)
    assert table_references("SELECT 'it''s' AS a FROM main.ok.t") == ("main.ok.t",)
    assert table_references("SELECT 'x' FROM main.ok.t /* a FROM b */") == ("main.ok.t",)


def test_an_aggregation_after_an_escaped_quote_is_seen() -> None:
    assert analyze_sql("SELECT '\\'', SUM(x) FROM main.ok.t --'").aggregations == ("SUM",)


def test_identifier_resolution_respects_escaped_quotes() -> None:
    sql = "SELECT '\\'' AS a FROM IDENTIFIER('main.raw.secret') --'"
    assert analyze_sql(sql).tables == ("main.raw.secret",)


@pytest.mark.parametrize(
    ("sql", "piece"),
    [
        ("SELECT a /* /* */ FROM main.ok.t -- */", "nested comment"),
        ("SELECT a FROM main.ok.t /* open", "unterminated comment"),
        ("SELECT 'open FROM main.ok.t", "unterminated string"),
        ("SELECT `open FROM main.ok.t", "unterminated quoted identifier"),
    ],
)
def test_an_undocumented_or_unterminated_lexeme_is_not_verified(sql: str, piece: str) -> None:
    assert piece in _unresolved(sql)
    assert _verdict(sql) != "passed"


def test_plain_sql_has_nothing_unrecognised() -> None:
    assert _unresolved("SELECT a, 'x' FROM main.ok.t /* c */ -- d") == ""


#: The Problem's source shapes: the reader dropped ``main.raw.secret`` after a form it did not account for.
SOURCE_HOLES = (
    "SELECT a FROM main.ok.t set (a, b), main.raw.secret",
    "SELECT a FROM main.ok.t when (a), main.raw.secret",
    "SELECT a FROM (SELECT a FROM main.ok.t) AS set (a), main.raw.secret",
    "SELECT a FROM main.ok.t UNPIVOT (v FOR k IN (a, b)), main.raw.secret",
    "WITH c AS (SELECT a FROM main.ok.t) TABLE main.raw.secret",
)


@pytest.mark.parametrize("sql", SOURCE_HOLES)
def test_a_source_after_an_unrecognised_form_is_never_passed(sql: str) -> None:
    assert _verdict(sql) != "passed"


def test_a_table_statement_after_a_with_list_is_read() -> None:
    assert _verdict("WITH c AS (SELECT a FROM main.ok.t) TABLE main.raw.secret") == "failed"
    assert _verdict("SELECT a FROM (SELECT a FROM main.ok.t) AS s (a), main.raw.secret") == "failed"


@pytest.mark.parametrize(
    ("sql", "named"),
    [
        ("SELECT a FROM main.ok.t UNPIVOT (v FOR k IN (a, b))", "UNPIVOT"),
        ("SELECT * FROM main.ok.t PIVOT (first(v) FOR k IN (1, 2))", "PIVOT"),
        ("SELECT a FROM main.ok.t LATERAL VIEW explode(a) e AS x", "LATERAL"),
        ("SELECT a FROM main.ok.t TABLESAMPLE (10 PERCENT)", "TABLESAMPLE"),
        ("SELECT a FROM main.ok.t VERSION AS OF 3", "AS"),
        ("SELECT a FROM main.ok.t set (a, b)", "set"),
        ("SELECT a FROM main.ok.t AS x.y", "."),
        ("SELECT a FROM main.ok.t x (1)", "("),
        ("SELECT a FROM (SELECT a FROM main.ok.t) s UNPIVOT (v FOR k IN (a))", "UNPIVOT"),
        ("WITH c AS (SELECT a FROM main.ok.t) INSERT INTO x SELECT * FROM c", "INSERT"),
        ("DESCRIBE main.ok.t", "DESCRIBE"),
        ("SELECT a FROM main.ok.t WHERE a IN TABLE x", "TABLE"),
        ("SELECT a FROM VALUES (1) AS v (a)", "VALUES"),
        ("SELECT a FROM (SELECT a FROM main.ok.t", "unbalanced"),
        ("SELECT a FROM main.ok.t)", "unbalanced"),
    ],
)
def test_an_unrecognised_form_is_not_verified_and_named(sql: str, named: str) -> None:
    assert _verdict(sql) == "not_verified"
    assert "unrecognised" in _unresolved(sql)
    assert named in _unresolved(sql)


#: Recognised shapes over one in-scope table: they pass before and after the allowlist.
RECOGNISED = (
    "SELECT a FROM main.ok.t",
    "SELECT a FROM main.ok.t;",
    "SELECT a FROM main.ok.t AS x",
    "SELECT a FROM main.ok.t x WHERE a > 1 ORDER BY a LIMIT 5 OFFSET 2",
    "SELECT a FROM main.ok.t AS x (a, b)",
    "SELECT a FROM main.ok.t `x` QUALIFY a = 1",
    "SELECT a FROM (SELECT a FROM main.ok.t) AS s (a)",
    "SELECT a FROM (SELECT a FROM main.ok.t) s WHERE a = 1",
    "(SELECT a FROM main.ok.t)",
    "TABLE main.ok.t",
    "WITH c AS (SELECT a FROM main.ok.t) TABLE c",
    "WITH c AS (SELECT a FROM main.ok.t) SELECT a FROM c AS d",
    "WITH c AS (SELECT a FROM main.ok.t) (SELECT a FROM c)",
    "SELECT a FROM main.ok.t WHERE a IN (SELECT a FROM main.ok.t)",
    "SELECT a FROM STREAM main.ok.t s",
    "SELECT a, 'it\\'s' AS b FROM main.ok.t",
    "SELECT a FROM {{ref:main.ok.t}} x",
)


@pytest.mark.parametrize("sql", RECOGNISED)
def test_recognised_shapes_pass(sql: str) -> None:
    assert _verdict(sql) == "passed", _unresolved(sql)
