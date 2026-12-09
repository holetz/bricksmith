"""The read-only statement guard: what it accepts, what it refuses and how it wraps."""

from __future__ import annotations

import pytest

from bricksmith.errors import ValidationError
from bricksmith.mcp.sqlguard import MAX_ROWS, guard_select, skeleton, wrap


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("SELECT 1", "SELECT 1"),
        ("  select a, b from lake.shop.visits where a > 2 ;  ", "select a, b from lake.shop.visits where a > 2"),
        ("WITH v AS (SELECT 1 AS x) SELECT x FROM v", "WITH v AS (SELECT 1 AS x) SELECT x FROM v"),
        ("SELECT 'drop table x; delete' AS note", "SELECT 'drop table x; delete' AS note"),
        ('SELECT `update`, "set" FROM t', 'SELECT `update`, "set" FROM t'),
        ("SELECT 'it\\'s; insert' FROM t", "SELECT 'it\\'s; insert' FROM t"),
        ("-- insert into t\nSELECT 1 /* ; drop */", "-- insert into t\nSELECT 1 /* ; drop */"),
        ("SELECT 1; -- trailing note", "SELECT 1"),
        ("SELECT replace(name, 'a', 'b') FROM t", "SELECT replace(name, 'a', 'b') FROM t"),
    ],
)
def test_accepted_statements(text: str, expected: str) -> None:
    assert guard_select(text) == expected


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("", "an empty statement"),
        ("  -- only a comment\n", "an empty statement"),
        ("INSERT INTO t VALUES (1)", "it starts with INSERT"),
        ("DELETE FROM t", "it starts with DELETE"),
        ("UPDATE t SET a = 1", "it starts with UPDATE"),
        ("MERGE INTO t USING s ON t.a = s.a WHEN MATCHED THEN DELETE", "it starts with MERGE"),
        ("CREATE TABLE t AS SELECT 1", "it starts with CREATE"),
        ("DROP TABLE t", "it starts with DROP"),
        ("GRANT SELECT ON t TO x", "it starts with GRANT"),
        ("USE CATALOG lake", "it starts with USE"),
        ("SET spark.sql.ansi.enabled = false", "it starts with SET"),
        ("CALL system.thing()", "it starts with CALL"),
        ("DESCRIBE TABLE t", "it starts with DESCRIBE"),
        ("SHOW TABLES", "it starts with SHOW"),
        ("SELECT 1; DROP TABLE t", "more than one statement"),
        ("SELECT 1;;", "more than one statement"),
        ("WITH d AS (DELETE FROM t) SELECT 1", "it names DELETE"),
        ("SELECT comment FROM t", "it names COMMENT"),
        ("SELECT 'unterminated", "an unterminated quoted text"),
        ("SELECT 1 /* open", "an unterminated block comment"),
    ],
)
def test_refused_statements(text: str, reason: str) -> None:
    with pytest.raises(ValidationError, match="query refused") as raised:
        guard_select(text)
    assert reason in raised.value.message


def test_skeleton_keeps_length_and_newlines() -> None:
    text = "SELECT 'a;b' -- c\n, `d` /* e\n */ FROM t"
    blank = skeleton(text)
    assert len(blank) == len(text)
    assert blank.count("\n") == text.count("\n")
    assert ";" not in blank
    assert "SELECT" in blank
    assert "FROM t" in blank


def test_wrap_caps_rows_and_survives_a_trailing_comment() -> None:
    assert wrap("SELECT 1 -- note", 5) == "SELECT * FROM (\nSELECT 1 -- note\n) AS q LIMIT 5"
    for bad in (0, MAX_ROWS + 1):
        with pytest.raises(ValidationError, match="limit"):
            wrap("SELECT 1", bad)


@pytest.mark.parametrize(
    "text",
    [
        "SELECT 1 -- c\rUNION ALL SELECT 1; DELETE FROM main.raw.secret",
        "SELECT 1 -- c\rUNION ALL SELECT 1",
        "SELECT 1 -- c\\\n; DELETE FROM t\n",
        "SELECT 1 -- c\\\nFROM t",
    ],
)
def test_a_line_comment_read_two_ways_is_refused(text: str) -> None:
    # Spark ends a line comment at \r or \n, continued over a backslash-newline; the first \n is the other reading.
    with pytest.raises(ValidationError, match="query refused") as raised:
        guard_select(text)
    assert "a line comment read two ways" in raised.value.message


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("SELECT 1 -- c\r\nFROM t", "SELECT 1 -- c\r\nFROM t"),
        ("SELECT 1 -- c\r", "SELECT 1 -- c"),
        ("SELECT 1 -- c\\", "SELECT 1 -- c\\"),
        ("SELECT 1 -- c\\\r\nFROM t", "SELECT 1 -- c\\\r\nFROM t"),
        ("SELECT 1 -- a \\ b\nFROM t", "SELECT 1 -- a \\ b\nFROM t"),
    ],
)
def test_a_line_comment_both_readings_agree_on_is_accepted(text: str, expected: str) -> None:
    assert guard_select(text) == expected
