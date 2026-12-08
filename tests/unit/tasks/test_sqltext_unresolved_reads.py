"""Reads the table reader cannot resolve are recorded, never dropped, beside an in-scope table."""

from __future__ import annotations

import pytest

from bricksmith.consumption import Consumer, KindConfig, check_consumer
from bricksmith.tasks.sqltext import opaque_sources, table_references

SCOPES = KindConfig(scopes=("main.ok",))

UNRESOLVED = (
    "SELECT a FROM main.ok.t, LATERAL read_files('/Volumes/main/raw/x')",
    "SELECT a FROM main.ok.t, (main.raw.secret)",
    "SELECT a FROM main.ok.t WHERE a IN (TABLE main.raw.secret)",
    "SELECT a FROM main.ok.t WHERE EXISTS (SELECT 1 FROM (main.raw.secret) s)",
    "SELECT a FROM main.ok.t, STREAM main.raw.secret",
    "SELECT a FROM main.ok.t, ((SELECT 1) x, main.raw.secret)",
)

#: A comma-joined table after ``JOIN ... ON/USING`` is a read like any other and is scope-checked.
AFTER_JOIN = (
    "SELECT a FROM main.ok.t a JOIN main.ok.u b ON a.k = b.k, main.raw.secret",
    "SELECT a FROM main.ok.t a JOIN main.ok.u b USING (k), main.raw.secret",
    "SELECT a FROM main.ok.t a JOIN main.ok.u b ON (a.k = b.k), main.raw.secret",
    "SELECT a FROM main.ok.t a JOIN main.ok.u b ON a.k = b.k, read_files('/x')",
)

STILL_PASSING = (
    "SELECT a FROM main.ok.t",
    "SELECT a FROM (SELECT b FROM main.ok.u) s",
    "SELECT a FROM main.ok.t, (VALUES (1)) v(a)",
    "SELECT a FROM (SELECT b FROM main.ok.u) s, LATERAL (SELECT 1) l",
    "SELECT a FROM STREAM main.ok.t",
    "WITH c AS (SELECT 1 FROM main.ok.t) SELECT * FROM c",
)


def _verdict(sql: str) -> str:
    return check_consumer(Consumer("d", "dashboard", queries=(("q", sql),)), SCOPES).verdict


@pytest.mark.parametrize("sql", UNRESOLVED)
def test_an_unresolved_read_beside_an_in_scope_table_is_never_passed(sql: str) -> None:
    assert _verdict(sql) != "passed"


@pytest.mark.parametrize("sql", STILL_PASSING)
def test_resolvable_shapes_still_pass(sql: str) -> None:
    assert _verdict(sql) == "passed"


def test_the_controls_hold() -> None:
    assert _verdict("SELECT a FROM main.raw.secret") == "failed"
    assert _verdict("SELECT a FROM main.ok.t, read_files('/x')") == "not_verified"


def test_a_stream_name_is_a_table_and_a_table_statement_is_read() -> None:
    assert table_references("SELECT a FROM STREAM main.raw.s") == ("main.raw.s",)
    assert table_references("TABLE main.raw.s") == ("main.raw.s",)
    assert opaque_sources("SELECT a FROM (main.raw.s)") == ("(...)",)


@pytest.mark.parametrize("sql", AFTER_JOIN)
def test_a_comma_joined_table_after_a_join_condition_is_read(sql: str) -> None:
    assert _verdict(sql) != "passed"


def test_a_comma_joined_name_after_a_join_condition_is_a_table() -> None:
    sql = "SELECT a FROM main.ok.t a JOIN main.ok.u b ON a.k = b.k, main.raw.secret"
    assert table_references(sql) == ("main.ok.t", "main.ok.u", "main.raw.secret")
    assert table_references("SELECT a FROM x JOIN y USING (k) WHERE a IN (1, 2) ORDER BY a, b") == ("x", "y")


def test_an_unresolved_source_after_a_join_condition_is_opaque() -> None:
    sql = "SELECT a FROM main.ok.t a JOIN main.ok.u b ON a.k = b.k, read_files('/x')"
    assert opaque_sources(sql) == ("read_files(...)",)
