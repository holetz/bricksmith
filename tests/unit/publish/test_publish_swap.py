"""Publishing a group: every swap or none, with an injected failure in the middle of the group."""

from __future__ import annotations

import copy
from dataclasses import replace

import pytest

from bricksmith.errors import PlanError
from bricksmith.publish import Destination, PublishPlan, PublishRecord
from bricksmith.publish.plan import DestinationRecord
from bricksmith.publish.swap import InMemoryPublisher, publish, rollback
from bricksmith.runner import InMemoryTableIO

NAMES = ("orders", "totals", "zones")
OLD = {f"lab.shop.{n}": [{"table": n, "rows": "old"}] for n in NAMES}
NEW = {f"lab.shop_wip.{n}": [{"table": n, "rows": "new"}] for n in NAMES}
PLAN = PublishPlan(
    "fingerprint", "all", tuple(Destination(f"lab.shop.{n}", f"lab.shop_wip.{n}", f"task.{n}", n) for n in NAMES)
)


class Failing(InMemoryPublisher):
    """Raises on the swap (after writing, with ``partial``) or on the undo of the named tables."""

    def __init__(
        self, io: InMemoryTableIO, *, swap: str = "", partial: bool = False, restore: str = "", drop: str = ""
    ) -> None:
        super().__init__(io)
        self.fail_swap, self.partial, self.fail_restore, self.fail_drop = swap, partial, restore, drop

    def swap(self, staging: str, consumed: str) -> None:
        if consumed == self.fail_swap:
            if self.partial:
                super().swap(staging, consumed)
            msg = f"injected failure publishing {consumed}"
            raise RuntimeError(msg)
        super().swap(staging, consumed)

    def restore(self, consumed: str, version: int) -> None:
        if consumed == self.fail_restore:
            msg = "injected restore failure"
            raise RuntimeError(msg)
        super().restore(consumed, version)

    def drop(self, physical: str) -> None:
        if physical == self.fail_drop:
            msg = "injected drop failure"
            raise RuntimeError(msg)
        super().drop(physical)


def tables(**extra: object) -> InMemoryTableIO:
    return InMemoryTableIO({**OLD, **NEW, **extra})


def states(record: PublishRecord) -> list[str]:
    return [d.state for d in record.destinations]


def test_a_successful_publication_swaps_every_destination() -> None:
    io = tables()
    record = publish(PLAN, InMemoryPublisher(io))
    assert record.outcome == "published"
    assert states(record) == ["published"] * 3
    assert all(io.tables[f"lab.shop.{n}"] == NEW[f"lab.shop_wip.{n}"] for n in NAMES)
    assert [d.previous_version for d in record.destinations] == [0, 0, 0]


def test_an_injected_failure_in_the_middle_leaves_every_destination_at_its_previous_version() -> None:
    io = tables()
    backend = Failing(io, swap="lab.shop.totals")
    record = publish(PLAN, backend)
    assert record.outcome == "rolled_back"
    assert {n: io.tables[n] for n in OLD} == OLD
    assert states(record) == ["restored", "unchanged", "unchanged"]
    assert "injected failure publishing lab.shop.totals" in record.error
    assert ("swap", "lab.shop_wip.zones", "lab.shop.zones") not in backend.calls
    assert backend.version("lab.shop.orders") == 2  # published as 1, restored as 2 with version 0's content


def test_a_failing_swap_that_changed_its_table_is_undone_too() -> None:
    io = tables()
    record = publish(PLAN, Failing(io, swap="lab.shop.totals", partial=True))
    assert record.outcome == "rolled_back"
    assert {n: io.tables[n] for n in OLD} == OLD
    assert states(record) == ["restored", "restored", "unchanged"]


def test_a_destination_that_did_not_exist_is_dropped_by_the_undo() -> None:
    io = tables()
    del io.tables["lab.shop.orders"]
    record = publish(PLAN, Failing(io, swap="lab.shop.zones"))
    assert record.outcome == "rolled_back"
    assert record.destinations[0].previous_version is None
    assert states(record) == ["dropped", "restored", "unchanged"]
    assert "lab.shop.orders" not in io.tables
    assert io.tables["lab.shop.totals"] == OLD["lab.shop.totals"]


def test_a_failed_undo_is_recorded_and_the_other_undos_still_run() -> None:
    io = tables()
    record = publish(PLAN, Failing(io, swap="lab.shop.zones", restore="lab.shop.orders"))
    assert record.outcome == "rollback_incomplete"
    orders, totals, _ = record.destinations
    assert (orders.state, orders.undo) == ("undo_failed", "restore lab.shop.orders to version 0")
    assert "injected restore failure" in orders.error
    assert totals.state == "restored"
    assert io.tables["lab.shop.totals"] == OLD["lab.shop.totals"]


def test_the_record_holds_every_previous_version_before_the_first_swap() -> None:
    io = tables()
    backend = InMemoryPublisher(io)
    backend.swap("lab.shop_wip.totals", "lab.shop.totals")  # totals already has a history: versions 0 and 1
    seen: list[PublishRecord] = []
    publish(PLAN, backend, on_record=seen.append)
    first = seen[0]
    assert first.outcome == "publishing"
    assert states(first) == ["pending"] * 3
    assert [d.previous_version for d in first.destinations] == [0, 1, 0]
    assert seen[-1].outcome == "published"
    assert len(seen) == 5  # before, after each of three swaps, at the end


def test_a_missing_staging_table_or_a_destination_without_history_changes_nothing() -> None:
    io = tables()
    del io.tables["lab.shop_wip.zones"]
    backend = InMemoryPublisher(io)
    with pytest.raises(PlanError, match=r"staging tables missing.*lab\.shop_wip\.zones"):
        publish(PLAN, backend)
    assert backend.calls == []

    class NoHistory(InMemoryPublisher):
        def version(self, physical: str) -> int | None:
            return None if physical == "lab.shop.totals" else super().version(physical)

    unversioned = NoHistory(tables())
    with pytest.raises(PlanError, match="no table history"):
        publish(PLAN, unversioned)
    assert unversioned.calls == []


def test_drop_staging_drops_only_after_every_swap_succeeded() -> None:
    io = tables()
    record = publish(PLAN, Failing(io, swap="lab.shop.zones"), drop_staging=True)
    assert record.outcome == "rolled_back"
    assert all(name in io.tables for name in NEW)

    io = tables()
    record = publish(PLAN, Failing(io, drop="lab.shop_wip.totals"), drop_staging=True)
    assert record.outcome == "published"
    assert set(io.tables) == {*OLD, "lab.shop_wip.totals"}
    assert record.error.startswith("staging tables not dropped: lab.shop_wip.totals")


def test_a_destination_retained_for_less_than_declared_refuses_publication_before_any_swap() -> None:
    io = tables()
    backend = InMemoryPublisher(io)
    backend.retention["lab.shop.totals"] = 2.0
    with pytest.raises(PlanError, match=r"retained for less than the declared 7 days.*lab\.shop\.totals \(2 days\)"):
        publish(PLAN, backend, min_retention_days=7)
    assert backend.calls == []
    assert {n: io.tables[n] for n in OLD} == OLD


def test_a_retention_equal_to_or_above_the_declared_one_publishes() -> None:
    backend = InMemoryPublisher(tables())
    backend.retention.update({"lab.shop.orders": 7.0, "lab.shop.totals": 90.0})
    assert publish(PLAN, backend, min_retention_days=7).outcome == "published"


def test_a_destination_that_does_not_exist_yet_is_not_checked_for_retention() -> None:
    io = tables()
    del io.tables["lab.shop.orders"]
    assert publish(PLAN, InMemoryPublisher(io), min_retention_days=7).outcome == "published"


class Unreadable(InMemoryPublisher):
    def retention_days(self, physical: str) -> float | None:
        if physical == "lab.shop.zones":
            msg = "cannot read properties"
            raise RuntimeError(msg)
        return None if physical == "lab.shop.totals" else 30.0


def test_a_retention_that_cannot_be_read_refuses_publication() -> None:
    backend = Unreadable(tables())
    with pytest.raises(PlanError) as error:
        publish(PLAN, backend, min_retention_days=7)
    assert "lab.shop.totals (retention unreadable)" in str(error.value)
    assert "lab.shop.zones (retention unreadable)" in str(error.value)
    assert backend.calls == []


def test_without_a_declared_minimum_retention_is_not_read() -> None:
    assert publish(PLAN, Unreadable(tables())).outcome == "published"


def published(io: InMemoryTableIO, backend: InMemoryPublisher | None = None) -> PublishRecord:
    record = publish(PLAN, backend or InMemoryPublisher(io))
    assert record.outcome == "published"
    return record


def test_a_rollback_restores_every_destination_of_a_published_group() -> None:
    io = tables()
    backend = InMemoryPublisher(io)
    seen: list[PublishRecord] = []
    result = rollback(published(io, backend), backend, on_record=seen.append)
    assert result.outcome == "rolled_back"
    assert states(result) == ["restored"] * 3
    assert {n: io.tables[n] for n in OLD} == OLD
    assert [c[1] for c in backend.calls if c[0] == "restore"] == [
        "lab.shop.zones",
        "lab.shop.totals",
        "lab.shop.orders",
    ]
    assert seen[-1] == result
    assert len(seen) == 4  # after each restore and at the end


def test_a_rollback_drops_a_destination_that_did_not_exist_before() -> None:
    io = tables()
    del io.tables["lab.shop.orders"]
    backend = InMemoryPublisher(io)
    result = rollback(published(io, backend), backend)
    assert states(result) == ["dropped", "restored", "restored"]
    assert "lab.shop.orders" not in io.tables
    assert io.tables["lab.shop.zones"] == OLD["lab.shop.zones"]


def test_a_failing_restore_is_recorded_and_the_others_still_restore_then_a_retry_finishes_it() -> None:
    io = tables()
    first = InMemoryPublisher(io)
    record = published(io, first)
    failing = Failing(io, restore="lab.shop.totals")
    failing.history = first.history
    stuck = rollback(record, failing)
    assert stuck.outcome == "rollback_incomplete"
    assert states(stuck) == ["restored", "undo_failed", "restored"]
    assert stuck.destinations[1].undo == "restore lab.shop.totals to version 0"
    assert "injected restore failure" in stuck.destinations[1].error
    assert io.tables["lab.shop.orders"] == OLD["lab.shop.orders"]
    done = rollback(stuck, first)
    assert done.outcome == "rolled_back"
    assert states(done) == ["restored"] * 3
    assert done.destinations[1].error == ""
    assert done.destinations[1].undo == ""
    assert [c[1] for c in first.calls if c[0] == "restore"][-1] == "lab.shop.totals"
    assert io.tables["lab.shop.totals"] == OLD["lab.shop.totals"]


def test_a_rollback_leaves_destinations_that_were_never_published_alone() -> None:
    io = tables()
    backend = InMemoryPublisher(io)
    record = publish(PLAN, Failing(io, swap="lab.shop.zones"))
    assert record.outcome == "rolled_back"
    with pytest.raises(PlanError, match="already rolled back"):
        rollback(record, backend)
    mixed = replace(record, outcome="published").with_destination(0, state="published", published_version=0)
    backend.history = {n: [copy.deepcopy(rows)] for n, rows in OLD.items()}
    result = rollback(mixed, backend)
    assert states(result) == ["restored", "restored", "unchanged"]
    assert [c[1] for c in backend.calls] == ["lab.shop.orders"]


def test_a_record_still_publishing_is_refused() -> None:
    record = replace(published(tables()), outcome="publishing")
    backend = InMemoryPublisher(tables())
    with pytest.raises(PlanError, match="not a finished publication"):
        rollback(record, backend)
    assert backend.calls == []


def test_a_rollback_refuses_a_destination_a_later_publication_moved_and_changes_nothing() -> None:
    io = tables()
    backend = InMemoryPublisher(io)
    first = published(io, backend)
    io.tables["lab.shop.orders"] = [{"later": "publication"}]
    backend.calls.clear()
    with pytest.raises(PlanError, match=r"lab\.shop\.orders: now at version 2, but the publication produced 1"):
        rollback(first, backend)
    assert backend.calls == []
    assert io.tables["lab.shop.orders"] == [{"later": "publication"}]


def test_a_forced_rollback_restores_a_moved_destination() -> None:
    io = tables()
    backend = InMemoryPublisher(io)
    first = published(io, backend)
    io.tables["lab.shop.orders"] = [{"later": "publication"}]
    result = rollback(first, backend, force=True)
    assert result.outcome == "rolled_back"
    assert io.tables["lab.shop.orders"] == OLD["lab.shop.orders"]


def test_a_record_without_the_published_version_is_refused_unless_forced() -> None:
    io = tables()
    backend = InMemoryPublisher(io)
    first = published(io, backend)
    legacy = replace(first, destinations=tuple(replace(d, published_version=None) for d in first.destinations))
    with pytest.raises(PlanError, match="no published version"):
        rollback(legacy, backend)
    assert rollback(legacy, backend, force=True).outcome == "rolled_back"


def test_the_published_version_is_recorded_and_round_trips() -> None:
    record = published(tables())
    assert [d.published_version for d in record.destinations] == [1, 1, 1]
    assert PublishRecord.from_json(record.to_json()) == record
    legacy = {k: v for k, v in record.destinations[0].to_dict().items() if k != "published_version"}
    assert DestinationRecord.from_dict(legacy).published_version is None
