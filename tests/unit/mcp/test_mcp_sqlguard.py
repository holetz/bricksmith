"""The read-only statement guard: what it accepts, what it refuses and how it wraps."""

from __future__ import annotations

import random
import re

import pytest

from bricksmith.errors import ValidationError
from bricksmith.mcp.sqlguard import MAX_ROWS, REFUSED, guard_select, skeleton, wrap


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
        ("SELECT 1 /* a /* b ; drop */ c ; drop */", "SELECT 1 /* a /* b ; drop */ c ; drop */"),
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


# Each case is read per SqlBaseLexer.g4: BRACKETED_COMMENT ``'/*' {!isHint()}? ( BRACKETED_COMMENT | . )*? '*/'``,
# SIMPLE_COMMENT, STRING_LITERAL / DOUBLEQUOTED_STRING (a backslash escapes one character), raw R'..' / R".." (no
# escapes) and BACKQUOTED_IDENTIFIER. ``None`` is what Spark reads as one statement (accepted); a string is the refusal.
_SPARK_READINGS = [
    # nested comments: each inner /* opens a level, each */ closes one
    ("SELECT 1 /* a /* b */ c */", None),
    ("SELECT 1 /* /* /* */ */ */ ; ", None),
    ("SELECT 1 /* /* */ ; DROP TABLE t */", None),  # one comment to the last */
    ("SELECT 1 /* a /* b */ c ; DROP TABLE t", "an unterminated block comment"),
    ("SELECT 1 /* a */ */ ; DROP TABLE t", "a */ outside a comment"),  # the stray */ is code
    # a /*+ nested in a comment never opens a level: the comment ends at the first */
    ("SELECT 1 /* x /*+ y */", None),
    ("SELECT 1 /* /*+ */ ; DROP TABLE t -- */", "more than one statement"),
    ("SELECT 1 /* /*+ */ */ ; DROP TABLE t", "a */ outside a comment"),
    ("SELECT 1 /* /* /*+ */ */ */ ; DROP TABLE t", "a */ outside a comment"),  # the third */ is stray code
    # a /*+ at the top level is HENT_START, code to Spark: refused, never modelled
    ("SELECT /*+ BROADCAST(t) */ 1 FROM t", "a hint comment"),
    ("SELECT 1 /*+ x */ ; DROP TABLE t", "a hint comment"),
    # overlaps: /*/ opens (the * is spent) and does not close
    ("SELECT 1 /*/ ; DROP TABLE t", "an unterminated block comment"),
    ("SELECT 1 /*/ */", None),
    ("SELECT 1 /**/", None),
    ("SELECT 1 /***/", None),
    ("SELECT 1 /* /*/ */ */", None),  # the inner /*/ opens a level
    ("SELECT 1 /* a", "an unterminated block comment"),
    # strings inside comments are text; comments inside strings are text
    ("SELECT 1 /* ' */ ; DROP TABLE t -- '", "more than one statement"),
    ("SELECT 1 /* ' */ , 2", None),
    ("SELECT '/*' ; DROP TABLE t ; '*/'", "more than one statement"),
    ("SELECT '/*' , 2 /* ' */", None),
    ("SELECT '--' , 2", None),
    ("SELECT 1 -- ' \n, 2", None),
    # backslash escapes one character in '..' and ".."; a raw literal has none
    ("SELECT 'a\\' ; DROP TABLE t ; ' FROM t", None),
    ("SELECT r'a\\' ; DROP TABLE t ; '", "an unterminated quoted text"),
    ('SELECT R"a\\" ; DROP TABLE t ; "', "an unterminated quoted text"),
    ("SELECT 'it\\'s' FROM t", None),
    ('SELECT "a\\" ; x" FROM t', None),
    # backquote: a doubled backquote is two adjacent identifiers, and there is no escape
    ("SELECT `a``b` FROM t", None),
    ("SELECT `a\\` ; DROP TABLE t ; `` FROM t", "more than one statement"),
    # unterminated forms
    ("SELECT 'a", "an unterminated quoted text"),
    ('SELECT "a', "an unterminated quoted text"),
    ("SELECT `a", "an unterminated quoted text"),
    ("SELECT 'a\\'", "an unterminated quoted text"),
    ("SELECT xr'a' FROM t", None),  # a word glued to r is an identifier, then an ordinary literal
]


@pytest.mark.parametrize(("text", "reading"), _SPARK_READINGS)
def test_the_guard_reads_comments_and_strings_as_the_spark_lexer_does(text: str, reading: str | None) -> None:
    if reading is None:
        assert guard_select(text) == text.strip().removesuffix(";").strip()
        return
    with pytest.raises(ValidationError, match="query refused") as raised:
        guard_select(text)
    assert reading in raised.value.message


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("SELECT 1 /* /* */ ' */ FROM t; DROP TABLE t; -- '", "more than one statement"),
        ("SELECT 1 /* a /* b */ c", "an unterminated block comment"),
        ("SELECT /*+ BROADCAST(t) */ 1 FROM t", "a hint comment"),
    ],
)
def test_nested_block_comments_and_hints(text: str, reason: str) -> None:
    with pytest.raises(ValidationError, match="query refused") as raised:
        guard_select(text)
    assert reason in raised.value.message


@pytest.mark.parametrize(
    "text",
    [
        "SELECT r'\\' AS a, 1 AS b; UPDATE t SET x = 1 --'",
        'SELECT R"\\" AS a; DELETE FROM t --"',
    ],
)
def test_a_raw_literal_ends_at_the_next_quote(text: str) -> None:
    with pytest.raises(ValidationError, match="query refused"):
        guard_select(text)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("SELECT r'\\' AS a FROM t", "SELECT r'\\' AS a FROM t"),
        ("SELECT R'a\\d; drop' AS a", "SELECT R'a\\d; drop' AS a"),
        ("SELECT chr'x\\'; insert' AS a", "SELECT chr'x\\'; insert' AS a"),
    ],
)
def test_raw_and_word_prefixed_literals(text: str, expected: str) -> None:
    # `chr'...'` is a word then a normal literal: its backslash still escapes the quote.
    assert guard_select(text) == expected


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


# One adversarial table: the bypass strings of #575, #584, #594 and #600 plus `*/` variants. A `*/` outside a comment is
# HENT_END to Spark by longest match, so the guard refuses it rather than reading it the way the lexer might not.
_ADVERSARIAL = (
    "SELECT 1 /* /* */ ' */ FROM t; DROP TABLE t; -- '",
    "SELECT 1 /* a /* b */ c ; DROP TABLE t",
    "SELECT 1 /*/ ; DROP TABLE t",
    "SELECT 1 */* ; DROP TABLE t */",
    "SELECT 1 */*",
    "SELECT 1 **/",
    "SELECT 1 */ /*",
    "SELECT 1 /*/ */*/ ; DROP TABLE t",
    "SELECT 1 /*/ */ */ ; DROP TABLE t",
    "SELECT 1 */ ; DROP TABLE t",
)


@pytest.mark.parametrize("text", _ADVERSARIAL)
def test_adversarial_comment_strings_are_never_accepted(text: str) -> None:
    with pytest.raises(ValidationError, match="query refused"):
        guard_select(text)


@pytest.mark.parametrize("text", ["SELECT 1 /* a /* b */ c ; DROP TABLE t */", "SELECT 1 /*/ ; DROP TABLE t */"])
def test_the_same_strings_closed_as_one_comment_stay_comments(text: str) -> None:
    assert guard_select(text) == text


@pytest.mark.parametrize("text", ["SELECT 1 */* ; DROP TABLE t */", "SELECT 1 **/", "SELECT 1 */ /*"])
def test_a_close_outside_a_comment_is_named(text: str) -> None:
    with pytest.raises(ValidationError, match=r"a \*/ outside a comment"):
        guard_select(text)


# The guard before line comments ended at \r, frozen as the oracle: whatever it refuses must stay refused.
_ORACLE_WORD = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def _oracle_refuses(text: str) -> bool:
    out, i, n = [], 0, len(text)
    while i < n:
        char = text[i]
        if text.startswith("--", i):
            end = text.find("\n", i)
            end = n if end < 0 else end
        elif text.startswith("/*", i):
            end = text.find("*/", i + 2)
            if end < 0:
                return True
            end += 2
        elif char in "'\"`":
            end = i + 1
            while end < n and text[end] != char:
                end += 2 if text[end] == "\\" and char != "`" else 1
            if end >= n:
                return True
            end += 1
        else:
            out.append(char)
            i += 1
            continue
        out.append("".join("\n" if c == "\n" else " " for c in text[i:end]))
        i = end
    blank = "".join(out).rstrip()
    blank = blank.removesuffix(";")
    words = [w.upper() for w in _ORACLE_WORD.findall(blank)]
    return ";" in blank or not words or words[0] not in ("SELECT", "WITH") or bool(set(words) & REFUSED)


_PIECES = (
    "SELECT", "WITH", "1", "t", "FROM", "UNION ALL", "DELETE", "DROP", "x", ";", ",", "(", ")", "'", '"', "`", "--",
    "/*", "*/", "\n", "\r", "\r\n", "\\", "\\\n", "\\\r\n", " ", "", "-- c\r", "-- c\\\n", "'a'", "`b`",
)  # fmt: skip


def test_no_statement_the_frozen_guard_refuses_is_accepted() -> None:
    draw = random.Random(505)  # noqa: S311 - a fixed corpus, not a secret
    refused, accepted = 0, []
    for _ in range(20000):
        pieces = [draw.choice(_PIECES) for _ in range(draw.randint(1, 10))]
        sql = draw.choice(("", " ")).join(pieces)
        if not _oracle_refuses(sql):
            continue
        refused += 1
        try:
            guard_select(sql)
        except ValidationError:
            pass
        else:
            accepted.append(sql)
    assert accepted == []
    assert refused > 20000 // 4
