"""The Delta publisher: versions from table history, swap by deep clone, undo by ``RESTORE`` or ``DROP``.

``CREATE OR REPLACE TABLE <consumed> DEEP CLONE <staging>`` replaces the consumed table's content as a
new version and keeps its history, so ``RESTORE TABLE ... TO VERSION AS OF`` reaches the version recorded
before publication. A consumed table that did not exist is created by the swap and dropped by the undo.
"""

from __future__ import annotations

import logging
import re
from typing import Any

from bricksmith.storage.history import current_version
from bricksmith.storage.sql import quote

LOG = logging.getLogger(__name__)

#: Delta's defaults when the table sets no retention property: the log keeps 30 days, deleted files 7.
_LOG_RETENTION = ("delta.logRetentionDuration", 30.0)
_FILE_RETENTION = ("delta.deletedFileRetentionDuration", 7.0)
_UNIT_DAYS = {"day": 1.0, "hour": 1 / 24, "week": 7.0}
_INTERVAL = re.compile(r"^\s*(?:interval\s+)?(\d+(?:\.\d+)?)\s+(day|hour|week)s?\s*$", re.IGNORECASE)


def _interval_days(text: str) -> float | None:
    """Parse ``interval N days|hours|weeks`` into days, or ``None`` when it is another form."""
    found = _INTERVAL.match(text)
    return float(found.group(1)) * _UNIT_DAYS[found.group(2).lower()] if found else None


class SparkPublisher:
    """A :class:`~bricksmith.publish.swap.Publisher` over a Spark session with Delta tables."""

    def __init__(self, spark: Any) -> None:  # noqa: ANN401 - a Spark session
        """Publish through ``spark``."""
        self.spark = spark

    def exists(self, physical: str) -> bool:
        """Tell whether the catalog has the table."""
        return bool(self.spark.catalog.tableExists(physical))

    def version(self, physical: str) -> int | None:
        """Return the latest Delta version, or ``None`` for a missing table or one without history."""
        return current_version(self.spark, physical)

    def swap(self, staging: str, consumed: str) -> None:
        """Replace ``consumed`` with a deep clone of ``staging`` (a new version; created when absent)."""
        self.spark.sql(f"CREATE OR REPLACE TABLE {quote(consumed)} DEEP CLONE {quote(staging)}")
        LOG.info("published %s from %s", consumed, staging)

    def retention_days(self, physical: str) -> float | None:
        """Return the shorter of the log and deleted-file retention in days, or ``None`` when one cannot be parsed."""
        rows = self.spark.sql(f"SHOW TBLPROPERTIES {quote(physical)}").collect()
        properties = {str(row["key"]): str(row["value"]) for row in rows}
        days: list[float] = []
        for key, default in (_LOG_RETENTION, _FILE_RETENTION):
            parsed = _interval_days(properties[key]) if key in properties else default
            if parsed is None:
                return None
            days.append(parsed)
        return min(days)

    def restore(self, consumed: str, version: int) -> None:
        """Restore ``consumed`` to ``version``."""
        self.spark.sql(self.undo_statement(consumed, version))
        LOG.info("restored %s to version %s", consumed, version)

    def drop(self, physical: str) -> None:
        """Drop the table when it exists."""
        self.spark.sql(f"DROP TABLE IF EXISTS {quote(physical)}")

    def undo_statement(self, consumed: str, version: int | None) -> str:
        """Return the SQL that undoes a publication of ``consumed``."""
        if version is None:
            return f"DROP TABLE IF EXISTS {quote(consumed)}"
        return f"RESTORE TABLE {quote(consumed)} TO VERSION AS OF {int(version)}"
