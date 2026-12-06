"""The shared partial-period ledger on the selected workspace: save, merge, delete and read a real Delta table."""

from __future__ import annotations

from typing import TYPE_CHECKING

from bricksmith.runner.partial import PartialPeriod, TablePartialLedger
from bricksmith.storage.sql import quote

if TYPE_CHECKING:
    from bricksmith.clients import Clients
    from bricksmith.context import ExecutionContext

TASK = "main.web.daily_visits"
OTHER = "main.web.o'neil_visits"
APRIL = "2026-04-30"


def _entry(task: str, values: tuple[str, ...]) -> PartialPeriod:
    return PartialPeriod(task, APRIL, task, (("region", values),))


def test_the_table_ledger_round_trips_on_the_workspace(
    remote_context: ExecutionContext, remote_clients: Clients, test_schema: str
) -> None:
    physical = f"{remote_context.catalog}.{test_schema}.partial_periods"
    ledger = TablePartialLedger(physical, remote_clients.spark)
    try:
        assert ledger.read() == {}
        assert not ledger.spark.catalog.tableExists(physical)

        first, other = _entry(TASK, ("north",)), _entry(OTHER, ("east",))
        ledger.save({first.key: first, other.key: other}, [])
        assert ledger.read() == {first.key: first, other.key: other}

        merged = _entry(TASK, ("north", "south"))
        ledger.save({merged.key: merged}, [])
        assert ledger.read() == {merged.key: merged, other.key: other}

        ledger.save({}, [other.key])
        assert ledger.read() == {merged.key: merged}
        assert ledger.spark.table(physical).count() == 1

        ledger.save({}, [merged.key])
        assert ledger.read() == {}
    finally:
        ledger.spark.sql(f"DROP TABLE IF EXISTS {quote(physical)}")
