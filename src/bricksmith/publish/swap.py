"""Swap a group's consumed tables to their staging tables, and undo every swap already made when one fails.

The previous version of every destination is read and recorded before the first swap. Swaps run in
plan order; when one raises, every destination already published (and the failing one, when its
version moved) is undone in reverse order: restored to its recorded version, or dropped when it did not
exist before. The contract is all or back for any failure the process sees; consumers may read a mix
of old and new tables while the swaps run, because the platform offers no multi-table transaction.
"""

from __future__ import annotations

import copy
import logging
import threading
from dataclasses import replace
from typing import TYPE_CHECKING, Protocol

from bricksmith.errors import PlanError, ValidationError
from bricksmith.publish.plan import (
    DROPPED,
    PENDING,
    PUBLISHED,
    PUBLISHING,
    RESTORED,
    ROLLBACK_INCOMPLETE,
    ROLLED_BACK,
    UNCHANGED,
    UNDO_FAILED,
    DestinationRecord,
    PublishPlan,
    PublishRecord,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from bricksmith.runner.io import InMemoryTableIO

LOG = logging.getLogger(__name__)


class Publisher(Protocol):
    """The table operations a publication needs; :class:`bricksmith.publish.spark.SparkPublisher` is the Delta one."""

    def exists(self, physical: str) -> bool:
        """Tell whether the table exists."""
        ...

    def version(self, physical: str) -> int | None:
        """Return the table's current version, or ``None`` when it does not exist or has no history."""
        ...

    def swap(self, staging: str, consumed: str) -> None:
        """Replace ``consumed`` with the content of ``staging`` as a new version (create it when absent)."""
        ...

    def retention_days(self, physical: str) -> float | None:
        """Return how many days the table keeps its history, or ``None`` when that cannot be read."""
        ...

    def restore(self, consumed: str, version: int) -> None:
        """Return ``consumed`` to ``version``."""
        ...

    def drop(self, physical: str) -> None:
        """Drop the table when it exists."""
        ...

    def undo_statement(self, consumed: str, version: int | None) -> str:
        """Return the statement that undoes a publication of ``consumed`` by hand."""
        ...


def _message(error: Exception) -> str:
    return f"{type(error).__name__}: {error}"


def publish(
    plan: PublishPlan,
    backend: Publisher,
    *,
    on_record: Callable[[PublishRecord], None] | None = None,
    drop_staging: bool = False,
    min_retention_days: int | None = None,
) -> PublishRecord:
    """Publish every destination of ``plan`` or none; return the record of what happened.

    ``on_record`` receives the record before the first swap and after every change, so a process that
    dies midway still leaves the versions to restore. Nothing changes when a staging table is missing or
    an existing destination has no version to return to. With ``drop_staging`` the staging tables are
    dropped once every swap succeeded; a failed drop is noted in the record and undoes nothing. With
    ``min_retention_days``, an existing destination whose history is kept for less (or unreadably) refuses
    the publication before any swap, because a rollback could not reach its recorded version.
    """
    emit = on_record or (lambda _record: None)
    record = _prepare(plan, backend, min_retention_days)
    emit(record)
    for index, item in enumerate(plan.destinations):
        try:
            backend.swap(item.staging, item.consumed)
        except Exception as error:  # noqa: BLE001 - any failure of a swap undoes the group
            LOG.warning("publishing %s failed; undoing the group: %s", item.consumed, error)
            record = replace(record, error=f"{item.consumed}: {_message(error)}")
            return _undo(record, index, backend, emit)
        record = record.with_destination(index, state=PUBLISHED, published_version=_produced(backend, item.consumed))
        emit(record)
    record = replace(record, outcome=PUBLISHED)
    if drop_staging:
        record = replace(record, error=_drop_staging(plan, backend))
    emit(record)
    return record


def _short_retention(plan: PublishPlan, backend: Publisher, minimum: int) -> list[str]:
    """Name the existing destinations whose history is kept for less than ``minimum`` days, or unreadably."""
    short: list[str] = []
    for d in plan.destinations:
        if not backend.exists(d.consumed):
            continue
        try:
            days = backend.retention_days(d.consumed)
        except Exception:  # noqa: BLE001 - an unreadable retention is refused rather than trusted
            days = None
        if days is None:
            short.append(f"{d.consumed} (retention unreadable)")
        elif days < minimum:
            short.append(f"{d.consumed} ({days:g} days)")
    return short


def _prepare(plan: PublishPlan, backend: Publisher, min_retention_days: int | None = None) -> PublishRecord:
    """Check every staging table and destination, then return the record of the versions before publication."""
    missing = [d.staging for d in plan.destinations if not backend.exists(d.staging)]
    if missing:
        msg = f"staging tables missing, nothing published: {', '.join(missing)}"
        raise PlanError(msg)
    if min_retention_days is not None:
        short = _short_retention(plan, backend, min_retention_days)
        if short:
            msg = (
                f"table history is retained for less than the declared {min_retention_days} days, "
                f"nothing published: {', '.join(short)}"
            )
            raise PlanError(msg)
    items: list[DestinationRecord] = []
    for d in plan.destinations:
        version = backend.version(d.consumed)
        if version is None and backend.exists(d.consumed):
            msg = f"{d.consumed} exists but has no table history to return to; nothing published"
            raise PlanError(msg)
        items.append(DestinationRecord(d.consumed, d.staging, d.task_id, version))
    return PublishRecord(plan.plan_fingerprint, plan.group, PUBLISHING, tuple(items))


def _produced(backend: Publisher, consumed: str) -> int | None:
    """Return the version a swap just produced, or ``None`` when it cannot be read (a rollback then needs force)."""
    try:
        return backend.version(consumed)
    except Exception:  # noqa: BLE001 - an unreadable version never fails a publication that already swapped
        return None


def _moved(backend: Publisher, item: DestinationRecord) -> bool:
    """Tell whether a destination whose swap failed may have changed (when unsure, it did)."""
    try:
        return backend.version(item.consumed) != item.previous_version
    except Exception:  # noqa: BLE001 - an unreadable version is undone rather than trusted
        return True


def _undo(
    record: PublishRecord, failed: int, backend: Publisher, emit: Callable[[PublishRecord], None]
) -> PublishRecord:
    """Undo the destinations published before ``failed`` (and ``failed`` itself when it moved), newest first."""
    undo = list(range(failed))
    if _moved(backend, record.destinations[failed]):
        undo.append(failed)
    for index in reversed(undo):
        item = record.destinations[index]
        try:
            if item.previous_version is None:
                backend.drop(item.consumed)
                state = DROPPED
            else:
                backend.restore(item.consumed, item.previous_version)
                state = RESTORED
            record = record.with_destination(index, state=state)
        except Exception as error:  # noqa: BLE001 - one failed undo must not stop the others
            LOG.error("undoing %s failed: %s", item.consumed, error)  # noqa: TRY400 - the record keeps the error
            statement = backend.undo_statement(item.consumed, item.previous_version)
            record = record.with_destination(index, state=UNDO_FAILED, error=_message(error), undo=statement)
        emit(record)
    for index, item in enumerate(record.destinations):
        if item.state == PENDING:
            record = record.with_destination(index, state=UNCHANGED)
    incomplete = any(item.state == UNDO_FAILED for item in record.destinations)
    record = replace(record, outcome=ROLLBACK_INCOMPLETE if incomplete else ROLLED_BACK)
    emit(record)
    return record


#: The destination states a rollback acts on: published ones, and undos that failed earlier.
ROLLBACKABLE = (PUBLISHED, UNDO_FAILED)


def check_rollbackable(record: PublishRecord) -> None:
    """Refuse a record a rollback cannot act on: an already rolled back group, or one left ``publishing``."""
    if record.outcome == ROLLED_BACK:
        msg = f"group {record.group} is already rolled back; nothing to restore"
        raise PlanError(msg)
    if record.outcome not in {PUBLISHED, ROLLBACK_INCOMPLETE}:
        msg = (
            f"the publish record of group {record.group} says {record.outcome!r}, not a finished publication; "
            "inspect the tables and the record by hand"
        )
        raise PlanError(msg)


def drifted(record: PublishRecord, backend: Publisher) -> dict[int, str]:
    """Map the index of each ``published`` destination a later change moved to the reason a rollback would refuse it.

    A destination is drifted when its current version is not the one the publication produced, or when the record
    carries no such version (it predates the field) or the current version cannot be read.
    """
    found: dict[int, str] = {}
    for index, item in enumerate(record.destinations):
        if item.state != PUBLISHED:
            continue
        if item.published_version is None:
            found[index] = f"{item.consumed}: the record has no published version to compare with"
            continue
        try:
            current = backend.version(item.consumed)
        except Exception as error:  # noqa: BLE001 - an unreadable version is refused rather than trusted
            found[index] = f"{item.consumed}: its current version cannot be read ({_message(error)})"
            continue
        if current != item.published_version:
            found[index] = (
                f"{item.consumed}: now at version {current}, but the publication produced {item.published_version}"
            )
    return found


def rollback(
    record: PublishRecord,
    backend: Publisher,
    *,
    on_record: Callable[[PublishRecord], None] | None = None,
    force: bool = False,
) -> PublishRecord:
    """Return every published destination of ``record`` to its recorded version, newest first; return the new record.

    Acts on destinations ``published`` (restored to ``previous_version``, or dropped when it did not exist) and
    ``undo_failed`` (retried); the others are left as they are. A failing restore is recorded with the statement
    that finishes it by hand and the rest still run. A record whose outcome is ``rolled_back`` has nothing to undo,
    and one still ``publishing`` was left by a process that died, with states nobody can trust: both are refused.
    A ``published`` destination whose current version is not the one the publication produced (a later publication
    or write moved it, or the record predates ``published_version``) refuses the whole rollback before any restore,
    unless ``force``.
    """
    check_rollbackable(record)
    if not force and (moved := drifted(record, backend)):
        msg = (
            "the tables changed after this publication, so a rollback would discard newer data "
            f"(nothing restored; pass force to restore anyway): {'; '.join(moved.values())}"
        )
        raise PlanError(msg)
    emit = on_record or (lambda _record: None)
    for index in reversed(range(len(record.destinations))):
        if record.destinations[index].state in ROLLBACKABLE:
            record = _restore_one(record, index, backend)
            emit(record)
    incomplete = any(item.state == UNDO_FAILED for item in record.destinations)
    record = replace(record, outcome=ROLLBACK_INCOMPLETE if incomplete else ROLLED_BACK)
    emit(record)
    return record


def _restore_one(record: PublishRecord, index: int, backend: Publisher) -> PublishRecord:
    item = record.destinations[index]
    try:
        if item.previous_version is None:
            backend.drop(item.consumed)
            return record.with_destination(index, state=DROPPED, error="", undo="")
        backend.restore(item.consumed, item.previous_version)
        return record.with_destination(index, state=RESTORED, error="", undo="")
    except Exception as error:  # noqa: BLE001 - one failed restore must not stop the others
        LOG.error("rolling back %s failed: %s", item.consumed, error)  # noqa: TRY400 - the record keeps the error
        statement = backend.undo_statement(item.consumed, item.previous_version)
        return record.with_destination(index, state=UNDO_FAILED, error=_message(error), undo=statement)


def _drop_staging(plan: PublishPlan, backend: Publisher) -> str:
    """Drop every staging table; return a note naming those that could not be dropped."""
    left: list[str] = []
    for item in plan.destinations:
        try:
            backend.drop(item.staging)
        except Exception as error:  # noqa: BLE001 - the publication stands; the staging table stays
            left.append(f"{item.staging} ({_message(error)})")
    return f"staging tables not dropped: {', '.join(left)}" if left else ""


class InMemoryPublisher:
    """A :class:`Publisher` over an :class:`~bricksmith.runner.InMemoryTableIO`'s tables, with a version history.

    A table's history starts when its version is first read; every swap and restore adds a version.
    """

    def __init__(self, io: InMemoryTableIO) -> None:
        """Publish within the tables of ``io``."""
        self.io = io
        self.history: dict[str, list[object]] = {}
        self.retention: dict[str, float] = {}
        self.calls: list[tuple[str, ...]] = []
        self._lock = threading.Lock()

    def _sync(self, physical: str) -> list[object]:
        versions = self.history.setdefault(physical, [])
        current = self.io.tables[physical]
        if not versions or versions[-1] != current:
            versions.append(copy.deepcopy(current))
        return versions

    def exists(self, physical: str) -> bool:
        """Tell whether ``physical`` is one of the tables."""
        return physical in self.io.tables

    def version(self, physical: str) -> int | None:
        """Return the index of the table's current content in its history, or ``None`` when it does not exist."""
        with self._lock:
            if physical not in self.io.tables:
                return None
            return len(self._sync(physical)) - 1

    def retention_days(self, physical: str) -> float | None:
        """Return the retention set in :attr:`retention` (30 days by default), or ``None`` when absent."""
        return self.retention.get(physical, 30.0) if physical in self.io.tables else None

    def swap(self, staging: str, consumed: str) -> None:
        """Copy ``staging`` onto ``consumed`` as a new version."""
        with self._lock:
            self.calls.append(("swap", staging, consumed))
            if staging not in self.io.tables:
                msg = f"table {staging!r} does not exist"
                raise ValidationError(msg)
            if consumed in self.io.tables:
                self._sync(consumed)
            self.io.tables[consumed] = copy.deepcopy(self.io.tables[staging])
            self._sync(consumed)

    def restore(self, consumed: str, version: int) -> None:
        """Return ``consumed`` to the content of ``version`` (a new version)."""
        with self._lock:
            self.calls.append(("restore", consumed, str(version)))
            versions = self.history.get(consumed, [])
            if not 0 <= version < len(versions):
                msg = f"{consumed} has no version {version}"
                raise ValidationError(msg)
            self.io.tables[consumed] = copy.deepcopy(versions[version])
            self._sync(consumed)

    def drop(self, physical: str) -> None:
        """Remove ``physical`` and its history."""
        with self._lock:
            self.calls.append(("drop", physical))
            self.io.tables.pop(physical, None)
            self.history.pop(physical, None)

    def undo_statement(self, consumed: str, version: int | None) -> str:
        """Describe the undo of ``consumed``."""
        return f"drop {consumed}" if version is None else f"restore {consumed} to version {version}"
