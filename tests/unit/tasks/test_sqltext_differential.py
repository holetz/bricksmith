"""Differential test: the allowlist reader never passes what the pre-change reader refused, and keeps what it passed.

The frozen reader in ``sqltext_before.py`` gives the verdict ``check_consumer`` gave before spec 499. Over a generated
corpus, every statement it made ``failed`` or ``not_verified`` is still not ``passed``, and a ``failed`` stays
``failed``. The one exception is a statement whose literals or comments the documented lexical rules end elsewhere
(a backslash escape or a nested comment) and that names no out-of-scope table anywhere in its text: the old reader
misplaced its literal, so its refusal was an accident, and passing it reads nothing outside the scope. Every
statement built only from recognised shapes that passed before still passes.

Spec 503 adds a FROM after ``distinct`` and line comments read by the Spark lexer (ended at ``\\r``, continued over a
backslash-newline): narrowing only, so the same two properties hold over those shapes.

Run: ``uv run pytest tests/unit/tasks/test_sqltext_differential.py -q``.
"""

# ruff: noqa: S608 - the corpus is SQL text built from test constants and never executed

from __future__ import annotations

import itertools

from bricksmith.consumption import Consumer, KindConfig, check_consumer
from tests.unit.tasks import sqltext_before
from tests.unit.tasks.test_sqltext_allowlist import LEXICAL_HOLES, RECOGNISED, SOURCE_HOLES
from tests.unit.tasks.test_sqltext_distinct_comments import COMMENT_HOLES, DISTINCT_HOLES
from tests.unit.tasks.test_sqltext_fail_closed import HOLES as FAIL_CLOSED_HOLES
from tests.unit.tasks.test_sqltext_fail_closed import PASSING as FAIL_CLOSED_PASSING
from tests.unit.tasks.test_sqltext_unresolved_reads import AFTER_JOIN, STILL_PASSING, UNRESOLVED

SCOPES = ("main.ok",)
INSIDE = ("main.ok.t", "`main`.`ok`.`t`", "{{ref:main.ok.t}}", "IDENTIFIER('main.ok.t')", "{{main.ok.t}}")
OUTSIDE = ("main.raw.secret", "`main`.raw.secret", "{{ref:main.raw.secret}}", "IDENTIFIER('main.raw.secret')")
SELECTS = (
    "a",
    "a, 'x' AS s",
    "a /* c */",
    "a -- c\n",
    "a -- c\r\n",
    "a, 'it''s' AS s",
    'a, "q" AS s',
    "a, 'it\\'s' AS s",
)
ALIASES = ("", " x", " AS x", " AS x (a, b)", " x (a)", " `x`")
TAILS = ("", " WHERE a = 1", " ORDER BY a", " LIMIT 3", " QUALIFY a = 1", ";", " WHERE a IN (SELECT a FROM main.ok.t)")
#: What may follow the first source before a second one: recognised forms and every form the reviews found.
AFTER_SOURCE = (
    "",
    " x",
    " AS x",
    " set",
    " when",
    " set (a, b)",
    " when (a)",
    " AS set (a)",
    " UNPIVOT (v FOR k IN (a, b))",
    " PIVOT (first(v) FOR k IN (1))",
    " TABLESAMPLE (1 ROWS)",
    " LATERAL VIEW explode(a) e AS x",
    " VERSION AS OF 1",
)
SECOND = (
    ", {out}",
    " JOIN {out} ON 1 = 1",
    " MINUS TABLE {out}",
    " UNION BY NAME TABLE {out}",
    " WHERE a IN (TABLE {out})",
    " WHERE EXISTS (SELECT 1 FROM {out})",
    "",
)
#: What may end a line comment: the Spark lexer ends it at ``\r`` or ``\n`` and continues it over a backslash-newline.
LINE_ENDS = ("\n", "\r\n", "\r", "\\\n", "\\\r\n", " \\ \n")
#: What may follow a line comment's end: a second source, or a bracketed comment that hides one from one reading.
AFTER_COMMENT = (
    ", {out}",
    " JOIN {out} ON 1 = 1",
    "/* {nl} , {out} */",
    "FROM {out}",
    " WHERE EXISTS (SELECT 1 FROM {out})",
)
#: A FROM written after ``distinct``: an alias, a field, a set quantifier and the comparison.
DISTINCT_SHAPES = (
    "SELECT a AS distinct FROM {out} WHERE EXISTS (SELECT 1 FROM {inside})",
    "SELECT t.distinct FROM {out} t WHERE EXISTS (SELECT 1 FROM {inside})",
    "SELECT is distinct FROM {out}, {inside}",
    "SELECT a FROM {inside} UNION DISTINCT FROM {out} SELECT a",
    "SELECT a FROM {inside} WHERE a IS DISTINCT FROM b",
    "SELECT a FROM {inside} WHERE a IS NOT DISTINCT FROM (SELECT b FROM {out})",
    "SELECT a IS DISTINCT FROM b FROM {inside}",
    "SELECT a IS NOT DISTINCT FROM (SELECT b FROM {out}) FROM {inside}",
    "SELECT a FROM {inside} WHERE a IS DISTINCT FROM FROM {out}",
    "SELECT a FROM {inside} WHERE x AND IS DISTINCT FROM {out}",
    "SELECT a FROM {inside} WHERE b IS DISTINCT FROM c UNION DISTINCT FROM {out} SELECT a",
)
QUOTES = ("'\\''", '"\\""', "'\\\\'", "r'\\'", "''''")


def _verdict(sql: str) -> str:
    consumer = Consumer("d", "dashboard", queries=(("q", sql),))
    return check_consumer(consumer, KindConfig(scopes=SCOPES)).verdict


def _wrapped(query: str) -> tuple[str, ...]:
    return (
        query,
        f"SELECT a FROM ({query}) s",
        f"WITH c AS ({query}) SELECT a FROM c",
        f"WITH c AS ({query}) TABLE c",
    )


def _recognised() -> list[str]:
    plain = (
        f"SELECT {select} FROM {source}{alias}{tail}"
        for select, source, alias, tail in itertools.product(SELECTS, INSIDE, ALIASES, TAILS)
    )
    corpus = [wrapped for query in plain for wrapped in _wrapped(query.rstrip(";"))]
    corpus += [f"TABLE {source}" for source in INSIDE]
    return [*corpus, *RECOGNISED, *STILL_PASSING, *FAIL_CLOSED_PASSING]


def _adversarial() -> list[str]:
    shapes = (
        f"SELECT a FROM {inside}{after}{second.format(out=out)}"
        for inside, after, second, out in itertools.product(INSIDE[:3], AFTER_SOURCE, SECOND, OUTSIDE)
    )
    corpus = [wrapped for query in shapes for wrapped in _wrapped(query)]
    corpus += [
        f"SELECT {quote} AS a, b FROM {first} --{quote[-1]} FROM {second}"
        for quote, (first, second) in itertools.product(QUOTES, (("main.raw.secret", "main.ok.t"), (INSIDE[0], "x")))
    ]
    corpus += [f"SELECT a /* /* */ FROM main.ok.t -- */ FROM {out}" for out in OUTSIDE]
    corpus += [f"WITH c AS (SELECT a FROM main.ok.t) TABLE {out}" for out in OUTSIDE]
    corpus += [
        f"SELECT a {head}-- c{end}{after.format(out=out, nl=nl)}"
        for head, end, after, out, nl in itertools.product(
            ("", "FROM main.ok.t "), LINE_ENDS, AFTER_COMMENT, OUTSIDE[:2], LINE_ENDS[:3]
        )
    ]
    corpus += [
        shape.format(out=out, inside=inside)
        for shape, out, inside in itertools.product(DISTINCT_SHAPES, OUTSIDE, INSIDE[:3])
    ]
    return [
        *corpus,
        *LEXICAL_HOLES,
        *SOURCE_HOLES,
        *FAIL_CLOSED_HOLES,
        *UNRESOLVED,
        *AFTER_JOIN,
        *DISTINCT_HOLES,
        *COMMENT_HOLES,
    ]


def _lexically_moved(sql: str) -> bool:
    """Tell whether the documented lexical rules may end a literal or comment elsewhere than the frozen reader."""
    return "\\" in sql or "\r" in sql or sql.count("/*") > 1


def _names_outside(sql: str) -> bool:
    """Tell whether an out-of-scope table name appears anywhere in ``sql``, literals and comments included."""
    return "raw" in sql


def test_nothing_refused_before_is_passed_now() -> None:
    corpus = dict.fromkeys([*_recognised(), *_adversarial()])
    assert len(corpus) > 5000
    regressions: list[str] = []
    for sql in corpus:
        before, after = sqltext_before.verdict(sql, SCOPES), _verdict(sql)
        if before != "passed" and after == "passed" and (not _lexically_moved(sql) or _names_outside(sql)):
            regressions.append(f"{before} -> passed: {sql}")
        elif before == "failed" and after != "failed" and not _lexically_moved(sql):
            regressions.append(f"failed -> {after}: {sql}")
    assert regressions == []


def test_recognised_shapes_that_passed_before_still_pass() -> None:
    corpus = dict.fromkeys(_recognised())
    passed_before = [sql for sql in corpus if sqltext_before.verdict(sql, SCOPES) == "passed"]
    assert len(passed_before) > 3000
    assert [sql for sql in passed_before if _verdict(sql) != "passed"] == []


def test_the_problem_statements_passed_before_and_are_refused_now() -> None:
    problem = (*LEXICAL_HOLES[:1], LEXICAL_HOLES[2], *SOURCE_HOLES)
    assert [sqltext_before.verdict(sql, SCOPES) for sql in problem] == ["passed"] * len(problem)
    assert "passed" not in [_verdict(sql) for sql in problem]


def test_the_503_problem_statements_passed_before_and_are_refused_now() -> None:
    problem = (*DISTINCT_HOLES[:2], *COMMENT_HOLES)  # the statements of the 503 Problem
    assert [sqltext_before.verdict(sql, SCOPES) for sql in problem] == ["passed"] * len(problem)
    assert "passed" not in [_verdict(sql) for sql in problem]
