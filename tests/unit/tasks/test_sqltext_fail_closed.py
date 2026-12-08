"""The table reader fails closed: no read outside a scope is passed, and an unknown source is not verified."""

from __future__ import annotations

import pytest

from bricksmith.consumption import Consumer, KindConfig, check_consumer
from bricksmith.tasks.sqltext import table_references

SCOPES = KindConfig(scopes=("main.ok",))

HOLES = (
    "SELECT a FROM main.ok.t MINUS TABLE main.raw.secret",
    "SELECT a FROM main.ok.t UNION BY NAME TABLE main.raw.secret",
    "SELECT a FROM main.ok.t set, main.raw.secret",
    "SELECT a FROM main.ok.t when, main.raw.secret",
    "SELECT a FROM secret WHERE a IN (WITH secret AS (SELECT 1 FROM main.ok.t) SELECT 1 FROM secret)",
    "WITH secret AS (SELECT 1 FROM secret) SELECT * FROM secret",
    "WITH a AS (SELECT 1 FROM b), b AS (SELECT 1 FROM main.ok.t) SELECT * FROM a",
    "SELECT * FROM (WITH c AS (SELECT 1 FROM main.ok.t) SELECT * FROM c) s, c",
    "WITH c AS (SELECT 1 FROM main.ok.t) SELECT 1 FROM c; SELECT 1 FROM c",
)

PASSING = (
    "WITH c AS (SELECT 1 FROM main.ok.t) SELECT * FROM c",
    "WITH a AS (SELECT 1 FROM main.ok.t), b AS (SELECT 1 FROM a) SELECT * FROM b",
    "SELECT * FROM (WITH c AS (SELECT 1 FROM main.ok.t) SELECT * FROM c) s",
    "WITH c (x) AS (SELECT 1 FROM main.ok.t) SELECT * FROM c",
)


def _verdict(sql: str) -> str:
    return check_consumer(Consumer("d", "dashboard", queries=(("q", sql),)), SCOPES).verdict


@pytest.mark.parametrize("sql", HOLES)
def test_a_read_outside_the_scope_is_failed(sql: str) -> None:
    assert _verdict(sql) == "failed"


@pytest.mark.parametrize("sql", PASSING)
def test_visible_ctes_and_in_scope_tables_still_pass(sql: str) -> None:
    assert _verdict(sql) == "passed"


def test_an_unrecognised_source_is_not_verified() -> None:
    assert _verdict("SELECT a FROM main.ok.t, :tbl") == "not_verified"


def test_a_recursive_cte_sees_itself_and_a_comma_list_stays_read() -> None:
    recursive = "WITH RECURSIVE r AS (SELECT 1 FROM main.ok.t UNION ALL SELECT 1 FROM r) SELECT * FROM r"
    assert table_references(recursive) == ("main.ok.t",)
    assert table_references("SELECT a FROM main.ok.t x, main.ok.u y") == ("main.ok.t", "main.ok.u")


def test_references_keep_their_order() -> None:
    sql = "SELECT a FROM main.ok.t MINUS TABLE main.raw.secret"
    assert table_references(sql) == ("main.ok.t", "main.raw.secret")
