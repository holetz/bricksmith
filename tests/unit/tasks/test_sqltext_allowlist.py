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
