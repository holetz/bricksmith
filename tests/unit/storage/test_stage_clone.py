"""``SparkTableIO.stage`` against a recording fake session: schema first, then a deep clone or a drop."""
# ruff: noqa: N802 - the fakes mirror the Spark method names

from __future__ import annotations

import pytest

from bricksmith.storage import SparkTableIO


class Catalog:
    def __init__(self, tables: set[str]) -> None:
        self.tables = tables

    def tableExists(self, name: str) -> bool:
        return name in self.tables


class Session:
    def __init__(self, tables: set[str], fail: str = "") -> None:
        self.catalog = Catalog(tables)
        self.sql_log: list[str] = []
        self.fail = fail

    def sql(self, statement: str) -> None:
        if self.fail and self.fail in statement:
            raise RuntimeError(self.fail)
        self.sql_log.append(statement)


def test_an_existing_source_is_deep_cloned_into_the_staging_name() -> None:
    session = Session({"core.sales.orders"})
    SparkTableIO(session).stage("core.sales.orders", "core.sales_staging.orders")
    assert session.sql_log == [
        "CREATE SCHEMA IF NOT EXISTS `core`.`sales_staging`",
        "CREATE OR REPLACE TABLE `core`.`sales_staging`.`orders` DEEP CLONE `core`.`sales`.`orders`",
    ]


def test_a_missing_source_drops_any_earlier_staging_table() -> None:
    session = Session(set())
    SparkTableIO(session).stage("core.sales.orders", "lab.sales_staging.orders")
    assert session.sql_log == [
        "CREATE SCHEMA IF NOT EXISTS `lab`.`sales_staging`",
        "DROP TABLE IF EXISTS `lab`.`sales_staging`.`orders`",
    ]


def test_names_are_quoted_part_by_part() -> None:
    session = Session({"core.odd`s.orders"})
    SparkTableIO(session).stage("core.odd`s.orders", "core.odd`s_staging.orders")
    assert session.sql_log[1] == (
        "CREATE OR REPLACE TABLE `core`.`odd``s_staging`.`orders` DEEP CLONE `core`.`odd``s`.`orders`"
    )


def test_a_failing_clone_raises_and_writes_nothing_more() -> None:
    session = Session({"core.sales.orders"}, fail="DEEP CLONE")
    with pytest.raises(RuntimeError, match="DEEP CLONE"):
        SparkTableIO(session).stage("core.sales.orders", "core.sales_staging.orders")
    assert session.sql_log == ["CREATE SCHEMA IF NOT EXISTS `core`.`sales_staging`"]
