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
