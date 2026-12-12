"""The read-only statement guard: the fail-closed subset it accepts, what it refuses and how it wraps."""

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
        ("SELECT 'it''s; insert' FROM t", "SELECT 'it''s; insert' FROM t"),
        ('SELECT "a"";drop" AS b', 'SELECT "a"";drop" AS b'),
        ("SELECT `a;b`, `drop table` FROM `x;y`.t", "SELECT `a;b`, `drop table` FROM `x;y`.t"),
        ("SELECT `a``b` FROM t", "SELECT `a``b` FROM t"),
        ("SELECT r'a; delete' AS a, R\"b\" AS b", "SELECT r'a; delete' AS a, R\"b\" AS b"),
        ("SELECT replace(name, 'a', 'b') FROM t", "SELECT replace(name, 'a', 'b') FROM t"),
        ("SELECT a - b, a / b, a * b FROM t", "SELECT a - b, a / b, a * b FROM t"),
        ("SELECT\ta\r\nFROM t\n", "SELECT\ta\r\nFROM t"),
        ("SELECT '$' AS d, x$y FROM t", "SELECT '$' AS d, x$y FROM t"),
    ],
)
def test_accepted_statements(text: str, expected: str) -> None:
    assert guard_select(text) == expected


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("", "an empty statement"),
        ("  ;", "an empty statement"),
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
        ("SELECT 'a'; DROP TABLE t; 'b'", "more than one statement"),
        ("WITH d AS (DELETE FROM t) SELECT 1", "it names DELETE"),
        ("SELECT comment FROM t", "it names COMMENT"),
        ("SELECT 'unterminated", "an unterminated quoted text"),
        ('SELECT "a', "an unterminated quoted text"),
        ("SELECT `a", "an unterminated quoted text"),
    ],
)
def test_refused_statements(text: str, reason: str) -> None:
    with pytest.raises(ValidationError, match="query refused") as raised:
        guard_select(text)
    assert reason in raised.value.message


@pytest.mark.parametrize(
    ("text", "construct"),
    [
        ("SELECT 1 -- note", "a SQL comment (--)"),
        ("-- insert into t\nSELECT 1", "a SQL comment (--)"),
        ("SELECT '--' , 2", "a SQL comment (--)"),
        ("SELECT a--b FROM t", "a SQL comment (--)"),
        ("SELECT 1 /* note */", "a SQL comment (/*)"),
        ("SELECT /*+ BROADCAST(t) */ 1 FROM t", "a SQL comment (/*)"),
        ("SELECT '/*' AS a", "a SQL comment (/*)"),
        ("SELECT 1 */ 2", "a comment close (*/)"),
        ("SELECT 'it\\'s' FROM t", "a backslash"),
        ("SELECT r'\\d+' AS a", "a backslash"),
        ("SELECT `a\\b` FROM t", "a backslash"),
        ("SELECT $$x$$ AS a", "a $$ quoted body"),
        ("SELECT 1\x00", "the control character U+0000"),
        ("SELECT 1\x0bFROM t", "the control character U+000B"),
        ("SELECT 1\x0c", "the control character U+000C"),
        ("SELECT 'a\x1b' AS b", "the control character U+001B"),
        ("SELECT 1\x7f", "the control character U+007F"),
        ("SELECT 1\x85", "the control character U+0085"),
    ],
)
def test_constructs_outside_the_subset_are_refused_anywhere_with_a_remedy(text: str, construct: str) -> None:
    with pytest.raises(ValidationError, match="query refused") as raised:
        guard_select(text)
    message = raised.value.message
    assert f"it contains {construct}" in message
    assert "remove" in message or "chr(92)" in message or "quoted string literal" in message


# The bypass strings each review round reproduced against the Spark-mirroring lexer: #575 (raw literal read with
# escapes), #584 (nested block comments), #594 (a /*+ inside a comment) and #600 (a */ lexed as HENT_END).
_BYPASSES = (
    "SELECT r'\\' AS a, 1 AS b; UPDATE t SET x = 1 --'",
    "SELECT 1 /* /* */ ' */ FROM t; DROP TABLE t; -- '",
    "SELECT 1 /* /*+ */ ; DROP TABLE t -- */",
    "SELECT 1 */* ; DROP TABLE t */",
)


@pytest.mark.parametrize("text", _BYPASSES)
def test_the_four_reproduced_bypasses_are_refused(text: str) -> None:
    with pytest.raises(ValidationError, match="query refused: it contains"):
        guard_select(text)


_ADVERSARIAL = (
    'SELECT R"\\" AS a; DELETE FROM t --"',
    "SELECT 1 /* a /* b */ c ; DROP TABLE t",
    "SELECT 1 /*/ ; DROP TABLE t",
    "SELECT 1 **/",
    "SELECT 1 */ /*",
    "SELECT 1 -- c\rUNION ALL SELECT 1; DELETE FROM main.raw.secret",
    "SELECT 1 -- c\\\n; DELETE FROM t\n",
    "SELECT 'a\\' ; DROP TABLE t ; ' FROM t",
    "SELECT `a\\` ; DROP TABLE t ; `` FROM t",
    "SELECT $$ ; DROP TABLE t ; $$",
)


@pytest.mark.parametrize("text", _ADVERSARIAL)
def test_adversarial_strings_are_never_accepted(text: str) -> None:
    with pytest.raises(ValidationError, match="query refused"):
        guard_select(text)


def test_skeleton_keeps_length_and_newlines() -> None:
    text = "SELECT 'a;b'\n, `d;e`, \"f;g\" FROM t"
    blank = skeleton(text)
    assert len(blank) == len(text)
    assert blank.count("\n") == text.count("\n")
    assert ";" not in blank
    assert "SELECT" in blank
    assert "FROM t" in blank


def test_wrap_caps_rows() -> None:
    assert wrap("SELECT 1", 5) == "SELECT * FROM (\nSELECT 1\n) AS q LIMIT 5"
    for bad in (0, MAX_ROWS + 1):
        with pytest.raises(ValidationError, match="limit"):
            wrap("SELECT 1", bad)


# The property: every accepted text has no comment marker, no backslash, no $$ and no control character, and once
# each quoted run is blanked up to its matching quote it holds no `;` and no refused word.
_ALPHABET = (
    "SELECT", "WITH", "select", "1", "t", "x", "FROM", "UNION ALL", " ", " ", "\n", "\r", "\t", ";", ",", "(", ")",
    "'", '"', "`", "-", "/", "*", "\\", "r", "R", "$", "\x00", "\x0b", "DROP", "delete", "Update", "SET",
    "'a'", "`b`", '"c"', "'x;y'", "`drop`",
)  # fmt: skip
_QUOTED = re.compile(r"'[^']*'|\"[^\"]*\"|`[^`]*`")
_PROPERTY_WORD = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def _holds(text: str) -> bool:
    if any(marker in text for marker in ("--", "/*", "*/", "\\", "$$")):
        return False
    if any(ord(c) < 32 and c not in "\t\r\n" for c in text):
        return False
    blank = _QUOTED.sub(lambda m: " " * len(m.group()), text).rstrip().removesuffix(";")
    if any(q in blank for q in "'\"`") or ";" in blank:
        return False
    return not {w.upper() for w in _PROPERTY_WORD.findall(blank)} & REFUSED


def test_every_accepted_text_is_inside_the_subset() -> None:
    draw = random.Random(602)  # noqa: S311 - a fixed corpus, not a secret
    accepted = 0
    for _ in range(40000):
        text = "".join(draw.choice(_ALPHABET) for _ in range(draw.randint(1, 14)))
        if draw.random() < 0.5:
            text = "SELECT " + text
        try:
            guard_select(text)
        except ValidationError:
            continue
        accepted += 1
        assert _holds(text), text
    assert accepted > 1000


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
