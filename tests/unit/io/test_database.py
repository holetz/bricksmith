"""Introspection and guarded deletes of ``SqlConnector`` on synthetic SQLite tables."""

from __future__ import annotations

import sqlite3
from typing import TYPE_CHECKING

import pytest

from bricksmith.errors import ValidationError
from bricksmith.io import ColumnInfo, DatabaseConnector, SecretRef, SqlConnector
from bricksmith.io.database import delete_statement, infer_dialect
from bricksmith.io.errors import IoError

if TYPE_CHECKING:
    from pathlib import Path


def _db(tmp_path: Path) -> str:
    path = str(tmp_path / "shop.db")
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE parcels (id INTEGER PRIMARY KEY, lane TEXT NOT NULL, weight REAL, note TEXT)")
    conn.execute("CREATE VIEW heavy AS SELECT id FROM parcels WHERE weight > 5")
    conn.executemany(
        "INSERT INTO parcels VALUES (?, ?, ?, ?)",
        [(1, "north", 2.0, None), (2, "north", 7.5, "x"), (3, "south", 9.0, None), (4, "east", 1.0, "y")],
    )
    conn.commit()
    conn.close()
    return path


def _remaining(path: str) -> list[int]:
    conn = sqlite3.connect(path)
    try:
        return [row[0] for row in conn.execute("SELECT id FROM parcels ORDER BY id")]
    finally:
        conn.close()


def test_connector_satisfies_the_protocol_and_infers_its_dialect(tmp_path: Path) -> None:
    connector = SqlConnector(sqlite3.connect, {"database": _db(tmp_path)})
    assert isinstance(connector, DatabaseConnector)
    assert connector.dialect == "sqlite"
    assert infer_dialect(sqlite3.connect) == "sqlite"
    assert infer_dialect(lambda **_: None) == "ansi"
    assert SqlConnector(sqlite3.connect, {}, dialect="ansi").dialect == "ansi"
    with pytest.raises(ValidationError, match="dialect"):
        SqlConnector(sqlite3.connect, {}, dialect="oracle-ish")


def test_table_exists_sees_tables_and_views(tmp_path: Path) -> None:
    connector = SqlConnector(sqlite3.connect, {"database": _db(tmp_path)})
    assert connector.table_exists("parcels")
    assert connector.table_exists("heavy")
    assert connector.table_exists("main.parcels")
    assert not connector.table_exists("missing")
    with pytest.raises(ValidationError, match="identifier"):
        connector.table_exists("parcels; DROP TABLE parcels")


def test_columns_reports_name_type_and_nullability_in_order(tmp_path: Path) -> None:
    connector = SqlConnector(sqlite3.connect, {"database": _db(tmp_path)})
    assert connector.columns("parcels") == (
        ColumnInfo("id", "INTEGER", nullable=False),
        ColumnInfo("lane", "TEXT", nullable=False),
        ColumnInfo("weight", "REAL", nullable=True),
        ColumnInfo("note", "TEXT", nullable=True),
    )
    assert connector.columns("missing") == ()


def test_delete_where_removes_only_matching_rows(tmp_path: Path) -> None:
    path = _db(tmp_path)
    connector = SqlConnector(sqlite3.connect, {"database": path})
    assert connector.delete_where("parcels", {"lane": "north", "note": None}) == 1
    assert _remaining(path) == [2, 3, 4]
    assert connector.delete_where("parcels", {"lane": "north"}) == 1
    assert connector.delete_where("parcels", {"lane": "nowhere"}) == 0
    assert _remaining(path) == [3, 4]


def test_delete_where_refuses_an_empty_condition_and_bad_names(tmp_path: Path) -> None:
    path = _db(tmp_path)
    connector = SqlConnector(sqlite3.connect, {"database": path})
    with pytest.raises(ValidationError, match="at least one"):
        connector.delete_where("parcels", {})
    with pytest.raises(ValidationError, match="identifier"):
        connector.delete_where("parcels", {"lane OR 1=1 --": "x"})
    assert _remaining(path) == [1, 2, 3, 4]


def test_delete_where_refuses_unknown_columns_and_tables(tmp_path: Path) -> None:
    path = _db(tmp_path)
    connector = SqlConnector(sqlite3.connect, {"database": path})
    with pytest.raises(ValidationError, match="colour"):
        connector.delete_where("parcels", {"colour": "colour"})
    with pytest.raises(ValidationError, match="unknown table"):
        connector.delete_where("missing", {"lane": "north"})
    assert _remaining(path) == [1, 2, 3, 4]


def test_delete_where_failure_is_classified_and_rolled_back(tmp_path: Path) -> None:
    path = _db(tmp_path)
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TRIGGER keep_south BEFORE DELETE ON parcels WHEN old.lane = 'south' "
        "BEGIN SELECT RAISE(ABORT, 'south parcels are kept'); END"
    )
    conn.commit()
    conn.close()
    connector = SqlConnector(sqlite3.connect, {"database": path})
    with pytest.raises(IoError, match="south parcels are kept"):
        connector.delete_where("parcels", {"note": None})
    assert _remaining(path) == [1, 2, 3, 4]


def test_delete_statement_binds_values_and_never_inlines_them() -> None:
    sql, args = delete_statement("ops.parcels", {"lane": "it's", "note": None}, "%s")
    assert sql == 'DELETE FROM "ops"."parcels" WHERE "lane" = %s AND "note" IS NULL'
    assert args == ["it's"]


def test_secrets_stay_out_of_introspection_errors(tmp_path: Path) -> None:
    token = "s3cr3t-value"  # noqa: S105 - synthetic

    def driver(**params: object) -> sqlite3.Connection:
        msg = f"refused for {params['password']}"
        raise sqlite3.OperationalError(msg)

    connector = SqlConnector(
        driver, {"password": "secret:db/pw"}, resolver=lambda ref: token if ref == SecretRef("db", "pw") else ""
    )
    with pytest.raises(IoError) as caught:
        connector.table_exists("parcels")
    assert token not in str(caught.value)
    del tmp_path
