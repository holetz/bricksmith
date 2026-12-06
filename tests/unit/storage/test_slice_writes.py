"""Writes under an execution slice: the in-slice check, the bounded replace and the scope on the table."""
# ruff: noqa: N802 - the fakes mirror the Spark method names

from __future__ import annotations

from typing import Any

import pytest

from bricksmith.storage import SparkTableIO, WriteSpecError
from bricksmith.storage.plan import CHECK, MUTATE, plan_write
from bricksmith.storage.spec import parse_write_spec

SCOPE = {"dimension": "zone", "column": "zone_code", "values": ["east", "o'west"], "selection": "@pilot"}
BOUND = "`zone_code` IN ('east', 'o\\'west')"
COLS = ["zone_code", "day", "visits"]


def steps(options: dict[str, Any], *, exists: bool = True) -> list[tuple[str, str]]:
    spec = parse_write_spec(options)
    plan = plan_write(
        "main.web.t", spec, operation=spec.strategy, input_columns=COLS, target_columns=COLS if exists else None
    )
    return [(step.kind, step.sql) for step in plan.steps]


def test_an_overwrite_replaces_only_the_slice_and_checks_the_input() -> None:
    planned = steps({"write": "overwrite", "slice": SCOPE})
    assert (CHECK, f"SELECT count(*) FROM {{input}} WHERE NOT coalesce({BOUND}, false)") in planned  # noqa: S608
    mutating = [sql for kind, sql in planned if kind == MUTATE]
    select = "SELECT `zone_code`, `day`, `visits` FROM {input}"
    assert mutating == [f"INSERT INTO `main`.`web`.`t` REPLACE WHERE {BOUND} {select}"]


def test_a_partition_replace_ands_the_slice_into_its_predicate() -> None:
    options = {
        "write": "replace_partitions",
        "partition_by": "day",
        "partitions": [{"day": "2026-04-30"}],
        "slice": SCOPE,
    }
    mutating = [sql for kind, sql in steps(options) if kind == MUTATE]
    assert len(mutating) == 1
    assert f"REPLACE WHERE ((`day` = '2026-04-30')) AND {BOUND} " in mutating[0]


def test_a_merge_only_checks_that_the_input_lies_in_the_slice() -> None:
    planned = steps({"write": "merge", "keys": ["zone_code", "day"], "slice": SCOPE})
    assert any(kind == CHECK and BOUND in sql for kind, sql in planned)
    assert all(BOUND not in sql for kind, sql in planned if kind == MUTATE)


def test_all_narrows_nothing() -> None:
    planned = steps({"write": "overwrite", "slice": {**SCOPE, "values": [], "selection": "all"}})
    assert [sql.split(" ", 2)[:2] for kind, sql in planned if kind == MUTATE] == [["INSERT", "OVERWRITE"]]
    assert not any(kind == CHECK for kind, _ in planned)


def test_a_new_table_is_created_from_the_checked_input() -> None:
    planned = steps({"write": "overwrite", "slice": SCOPE}, exists=False)
    assert any(kind == CHECK and BOUND in sql for kind, sql in planned)
    assert [sql.split(" ", 2)[:2] for kind, sql in planned if kind == MUTATE] == [["CREATE", "TABLE"]]


def test_the_slice_rides_in_the_spec_and_a_malformed_one_is_refused() -> None:
    spec = parse_write_spec({"write": "overwrite", "slice": SCOPE})
    assert spec.to_dict()["slice"] == {
        "column": "zone_code", "dimension": "zone", "selection": "@pilot", "values": ["east", "o'west"]
    }  # fmt: skip
    assert "slice" not in parse_write_spec({"write": "overwrite"}).to_dict()
    with pytest.raises(WriteSpecError, match="slice must be a mapping"):
        parse_write_spec({"write": "overwrite", "slice": "east"})
    with pytest.raises(WriteSpecError, match="slice column"):
        parse_write_spec({"write": "overwrite", "slice": {**SCOPE, "column": "not a column"}})


class Row(dict):  # type: ignore[type-arg]
    def __getitem__(self, key: Any) -> Any:  # noqa: ANN401
        return list(self.values())[key] if isinstance(key, int) else super().__getitem__(key)


class Frame:
    def __init__(self, columns: list[str], rows: list[dict[str, Any]]) -> None:
        self.columns, self.rows = columns, rows

    def limit(self, n: int) -> Frame:
        return Frame(self.columns, self.rows[:n])

    def collect(self) -> list[Row]:
        return [Row(r) for r in self.rows]

    def createOrReplaceTempView(self, name: str) -> None:
        pass


class Result:
    def __init__(self, rows: list[Row]) -> None:
        self.rows = rows

    def collect(self) -> list[Row]:
        return self.rows


class Catalog:
    def tableExists(self, name: str) -> bool:  # noqa: ARG002 - the target exists
        return True

    def dropTempView(self, name: str) -> None:
        pass


class Spark:
    def __init__(self) -> None:
        self.statements: list[str] = []
        self.catalog = Catalog()

    def table(self, name: str) -> Frame:  # noqa: ARG002 - one table
        return Frame(COLS, [])

    def sql(self, text: str) -> Result:
        self.statements.append(text)
        return Result([Row(version=3)] if text.startswith("DESCRIBE HISTORY") else [Row(c=0)])


def test_the_spark_backend_records_the_scope_as_table_properties() -> None:
    spark = Spark()
    data = Frame(COLS, [{"zone_code": "east", "day": "2026-04-30", "visits": 1}])
    SparkTableIO(spark).write("main.web.t", data, operation="overwrite", options={"slice": SCOPE})
    replace = [s for s in spark.statements if s.startswith("INSERT INTO")]
    assert len(replace) == 1
    assert BOUND in replace[0]
    assert [s for s in spark.statements if s.startswith("ALTER")] == [
        (
            "ALTER TABLE `main`.`web`.`t` SET TBLPROPERTIES ('bricksmith.slice.column' = 'zone_code', "
            "'bricksmith.slice.dimension' = 'zone', 'bricksmith.slice.selection' = '@pilot', "
            "'bricksmith.slice.values' = 'east,o\\'west')"
        )
    ]
