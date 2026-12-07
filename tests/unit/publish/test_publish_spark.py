"""``SparkPublisher`` against a recording fake session: history reads, deep-clone swaps, restores and drops."""
# ruff: noqa: N802 - the fakes mirror the Spark method names

from __future__ import annotations

from typing import Any

import pytest

from bricksmith.errors import PlanError
from bricksmith.publish import Destination, PublishPlan
from bricksmith.publish.spark import SparkPublisher
from bricksmith.publish.swap import publish


class Result:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.rows = rows

    def collect(self) -> list[dict[str, Any]]:
        return self.rows


class Catalog:
    def __init__(self, tables: set[str]) -> None:
        self.tables = tables

    def tableExists(self, name: str) -> bool:
        return name in self.tables


class Session:
    """Answers ``DESCRIBE HISTORY`` from ``versions`` and records every other statement."""

    def __init__(
        self, versions: dict[str, int], fail: str = "", properties: dict[str, dict[str, str]] | None = None
    ) -> None:
        self.versions = versions
        self.properties = properties or {}
        self.catalog = Catalog(set(versions) | {"lab.shop_wip.orders", "lab.shop_wip.totals"})
        self.sql_log: list[str] = []
        self.fail = fail

    def sql(self, statement: str) -> Result:
        if statement.startswith("DESCRIBE HISTORY"):
            name = statement.split()[2].replace("`", "")
            return Result([{"version": self.versions[name]}])
        if statement.startswith("SHOW TBLPROPERTIES"):
            name = statement.split()[2].replace("`", "")
            return Result([{"key": k, "value": v} for k, v in self.properties.get(name, {}).items()])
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


def retention(properties: dict[str, str]) -> float | None:
    session = Session({"lab.shop.orders": 1}, properties={"lab.shop.orders": properties})
    return SparkPublisher(session).retention_days("lab.shop.orders")


def test_retention_defaults_to_the_shorter_delta_default_when_no_property_is_set() -> None:
    assert retention({}) == 7.0  # log 30 days, deleted files 7 days


def test_retention_is_the_shorter_of_the_log_and_the_deleted_file_duration() -> None:
    assert retention({"delta.logRetentionDuration": "interval 90 days"}) == 7.0
    assert retention({"delta.deletedFileRetentionDuration": "interval 2 weeks"}) == 14.0
    both = {"delta.logRetentionDuration": "interval 3 days", "delta.deletedFileRetentionDuration": "interval 48 hours"}
    assert retention(both) == 2.0
    assert retention({"delta.logRetentionDuration": "INTERVAL 1 DAY"}) == 1.0


def test_a_retention_property_in_another_form_is_unreadable() -> None:
    assert retention({"delta.logRetentionDuration": "forever"}) is None
    assert retention({"delta.deletedFileRetentionDuration": "interval 1 month"}) is None


def test_retention_reads_only_table_properties_and_changes_nothing() -> None:
    session = Session({"lab.shop.orders": 1})
    SparkPublisher(session).retention_days("lab.shop.orders")
    assert session.sql_log == []


def test_publication_with_a_short_retention_refuses_before_any_statement() -> None:
    session = Session({"lab.shop.orders": 3, "lab.shop.totals": 5})
    with pytest.raises(PlanError, match=r"declared 8 days.*lab\.shop\.orders \(7 days\)"):
        publish(PLAN, SparkPublisher(session), min_retention_days=8)
    assert session.sql_log == []
    assert publish(PLAN, SparkPublisher(session), min_retention_days=7).outcome == "published"
