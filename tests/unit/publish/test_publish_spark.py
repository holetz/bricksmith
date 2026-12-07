"""``SparkPublisher`` against a recording fake session: history reads, deep-clone swaps, restores and drops."""
# ruff: noqa: N802 - the fakes mirror the Spark method names

from __future__ import annotations

from bricksmith.publish import Destination, PublishPlan
from bricksmith.publish.spark import SparkPublisher
from bricksmith.publish.swap import publish


class Result:
    def __init__(self, rows: list[dict[str, int]]) -> None:
        self.rows = rows

    def collect(self) -> list[dict[str, int]]:
        return self.rows


class Catalog:
    def __init__(self, tables: set[str]) -> None:
        self.tables = tables

    def tableExists(self, name: str) -> bool:
        return name in self.tables


class Session:
    """Answers ``DESCRIBE HISTORY`` from ``versions`` and records every other statement."""

    def __init__(self, versions: dict[str, int], fail: str = "") -> None:
        self.versions = versions
        self.catalog = Catalog(set(versions) | {"lab.shop_wip.orders", "lab.shop_wip.totals"})
        self.sql_log: list[str] = []
        self.fail = fail

    def sql(self, statement: str) -> Result:
        if statement.startswith("DESCRIBE HISTORY"):
            name = statement.split()[2].replace("`", "")
            return Result([{"version": self.versions[name]}])
        self.sql_log.append(statement)
        if self.fail and self.fail in statement:
            raise RuntimeError(self.fail)
        return Result([])


PLAN = PublishPlan(
    "fp",
    "all",
    (
        Destination("lab.shop.orders", "lab.shop_wip.orders", "t1", "orders"),
        Destination("lab.shop.totals", "lab.shop_wip.totals", "t2", "totals"),
    ),
)


def test_versions_come_from_table_history_and_a_missing_table_has_none() -> None:
    publisher = SparkPublisher(Session({"lab.shop.orders": 7}))
    assert publisher.version("lab.shop.orders") == 7
    assert publisher.version("lab.shop.totals") is None
    assert publisher.exists("lab.shop_wip.orders")
    assert not publisher.exists("lab.shop.totals")


def test_a_swap_deep_clones_the_staging_table_onto_the_consumed_name() -> None:
    session = Session({"lab.shop.orders": 3, "lab.shop.totals": 5})
    record = publish(PLAN, SparkPublisher(session))
    assert record.outcome == "published"
    assert session.sql_log == [
        "CREATE OR REPLACE TABLE `lab`.`shop`.`orders` DEEP CLONE `lab`.`shop_wip`.`orders`",
        "CREATE OR REPLACE TABLE `lab`.`shop`.`totals` DEEP CLONE `lab`.`shop_wip`.`totals`",
    ]


def test_a_failing_swap_restores_the_published_tables_to_their_recorded_versions() -> None:
    session = Session({"lab.shop.orders": 3, "lab.shop.totals": 5}, fail="`shop`.`totals` DEEP CLONE")
    record = publish(PLAN, SparkPublisher(session))
    assert record.outcome == "rolled_back"
    assert session.sql_log[-1] == "RESTORE TABLE `lab`.`shop`.`orders` TO VERSION AS OF 3"
    assert [d.state for d in record.destinations] == ["restored", "unchanged"]


def test_a_destination_that_did_not_exist_is_dropped_and_names_are_quoted() -> None:
    session = Session({"lab.shop.totals": 5}, fail="`shop`.`totals` DEEP CLONE")
    record = publish(PLAN, SparkPublisher(session))
    assert record.outcome == "rolled_back"
    assert session.sql_log[-1] == "DROP TABLE IF EXISTS `lab`.`shop`.`orders`"
    publisher = SparkPublisher(session)
    assert publisher.undo_statement("lab.odd`s.t", 2) == "RESTORE TABLE `lab`.`odd``s`.`t` TO VERSION AS OF 2"
    assert publisher.undo_statement("lab.s.t", None) == "DROP TABLE IF EXISTS `lab`.`s`.`t`"
