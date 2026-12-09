"""No word makes the consumption reader skip a FROM, and line comments end where the Spark lexer ends them.

Line comments follow the public Spark grammar (``SqlBaseLexer.g4``),
``SIMPLE_COMMENT: '--' ('\\\\\\n' | ~[\\r\\n])* '\\r'? '\\n'?``: a comment ends at ``\\r`` or ``\\n`` and
continues over a backslash-newline. Where that end differs from the first ``\\n``, the reading is not verified.
"""

from __future__ import annotations

import pytest

from bricksmith.consumption import Consumer, KindConfig, check_consumer
from bricksmith.tasks.sqltext import table_references, unrecognised_text

SCOPES = KindConfig(scopes=("main.ok",))


def _verdict(sql: str) -> str:
    return check_consumer(Consumer("d", "dashboard", queries=(("q", sql),)), SCOPES).verdict


#: A FROM written after ``distinct`` (an alias or a field named ``distinct``) that reads outside the scope.
DISTINCT_HOLES = (
    "SELECT a AS distinct FROM other.cat.tbl WHERE EXISTS (SELECT 1 FROM main.ok.t)",
    "SELECT t.distinct FROM other.cat.tbl t WHERE EXISTS (SELECT 1 FROM main.ok.t)",
    "SELECT is distinct FROM other.cat.tbl WHERE EXISTS (SELECT 1 FROM main.ok.t)",
    "SELECT a FROM main.ok.t UNION DISTINCT FROM other.cat.tbl SELECT a",
)
#: The warehouse reads ``other.cat.tbl`` in each: a line comment ends at ``\r`` and continues over backslash-newline.
COMMENT_HOLES = (
    "SELECT a FROM main.ok.t -- c\r, other.cat.tbl",
    "SELECT a -- c\rFROM other.cat.tbl -- \n FROM main.ok.t",
    "SELECT a --\\\n/*\nFROM other.cat.tbl --\\\n*/ FROM main.ok.t",
)


@pytest.mark.parametrize("sql", DISTINCT_HOLES)
def test_a_from_after_distinct_is_never_passed(sql: str) -> None:
    assert _verdict(sql) != "passed"
    assert any("DISTINCT" in piece for piece in unrecognised_text(sql))


#: The null-safe comparison, in each place an expression stands: its operands are read, no column is a table.
COMPARISONS = (
    "SELECT a FROM main.ok.t WHERE a IS DISTINCT FROM b",
    "SELECT * FROM main.ok.t WHERE a IS NOT DISTINCT FROM b",
    "SELECT a IS DISTINCT FROM b FROM main.ok.t",
    "SELECT a FROM main.ok.t WHERE t.a is not distinct from other.cat.col",
    "SELECT a FROM main.ok.t WHERE (a + 1) IS DISTINCT FROM 'x'",
    "SELECT a FROM main.ok.t WHERE `a` IS DISTINCT FROM NULL",
    "SELECT a FROM main.ok.t x JOIN main.ok.u y ON x.a IS NOT DISTINCT FROM y.a",
    "SELECT CASE WHEN a IS DISTINCT FROM 1 THEN 2 END FROM main.ok.t",
)
#: Where the text after ``DISTINCT`` stays unrecognised: no operand on a side, or ``is`` is an alias or a field.
STILL_FLAGGED = (
    "SELECT a FROM main.ok.t WHERE a IS DISTINCT FROM",
    "SELECT a FROM main.ok.t WHERE a IS DISTINCT FROM FROM other.cat.tbl",
    "SELECT a FROM main.ok.t WHERE a IS DISTINCT FROM WHERE",
    "SELECT a FROM main.ok.t WHERE IS DISTINCT FROM b",
    "SELECT a FROM main.ok.t WHERE a AND IS NOT DISTINCT FROM b",
    "SELECT t.is distinct FROM other.cat.tbl t WHERE EXISTS (SELECT 1 FROM main.ok.t)",
    "SELECT a, is distinct FROM other.cat.tbl WHERE EXISTS (SELECT 1 FROM main.ok.t)",
)


@pytest.mark.parametrize("sql", COMPARISONS)
def test_is_distinct_from_is_a_comparison_and_reads_no_column_as_a_table(sql: str) -> None:
    assert unrecognised_text(sql) == ()
    assert _verdict(sql) == "passed"
    assert table_references(sql) == ("main.ok.t",) or table_references(sql) == ("main.ok.t", "main.ok.u")


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT a FROM main.ok.t WHERE a IS DISTINCT FROM (SELECT b FROM other.cat.tbl)",
        "SELECT a FROM main.ok.t WHERE a IS NOT DISTINCT FROM (SELECT b FROM other.cat.tbl LIMIT 1) AND b > 0",
    ],
)
def test_a_subquery_operand_of_the_comparison_is_read(sql: str) -> None:
    assert "other.cat.tbl" in table_references(sql)
    assert _verdict(sql) == "failed"


@pytest.mark.parametrize("sql", STILL_FLAGGED)
def test_a_from_after_distinct_without_both_operands_is_never_passed(sql: str) -> None:
    assert _verdict(sql) != "passed"
    assert any("DISTINCT" in piece for piece in unrecognised_text(sql))


@pytest.mark.parametrize("sql", COMMENT_HOLES)
def test_a_read_after_a_line_comment_ends_per_the_spark_lexer_is_failed(sql: str) -> None:
    assert _verdict(sql) == "failed"
    assert "other.cat.tbl" in table_references(sql)


def test_a_comment_continued_over_a_backslash_newline_hides_the_next_line_and_is_not_verified() -> None:
    sql = "SELECT a FROM main.ok.t -- c\\\n, main.raw.secret"
    assert table_references(sql) == ("main.ok.t",)
    assert _verdict(sql) == "not_verified"


@pytest.mark.parametrize(
    "sql",
    ["SELECT a -- c\r\nFROM main.ok.t", "SELECT a -- c\nFROM main.ok.t", "SELECT a FROM main.ok.t -- c"],
)
def test_a_line_comment_both_readings_end_alike_still_passes(sql: str) -> None:
    assert _verdict(sql) == "passed"
    assert unrecognised_text(sql) == ()
