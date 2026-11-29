"""The versioned serving layer: small per-run tables a reader selects instead of scanning the monitor's history.

At the end of a run with ``serving`` on, each monitor replaces a few tables (latest status, open alerts with their
latest action, series index, incidents) from the dashboard views it already trusts, so their counts match the views
by construction. Every row carries the audit columns below: the contract version, the run that wrote it and when.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from bricksmith.monitor.errors import MonitorError

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

#: Bumped whenever a monitor's column set below changes; readers compare it with the one they were written against.
SERVING_VERSION = 1
STATUS = "serving_status"
ALERTS = "serving_alerts"
SERIES_INDEX = "serving_series_index"
INCIDENTS = "serving_incidents"
KINDS = (STATUS, ALERTS, SERIES_INDEX, INCIDENTS)
#: The columns every serving row carries after the monitor's own.
AUDIT_COLUMNS = ("serving_version", "run_id", "served_at")


def audit_select(run_id: str, served_at: str) -> str:
    """Return the select-list tail that stamps a serving row with the version, the run id and the time."""
    for value in (run_id, served_at):
        if "'" in value or "\\" in value:
            msg = f"serving: run id and time must not hold quotes or backslashes; got {value!r}"
            raise MonitorError(msg)
    return f"{SERVING_VERSION} AS `serving_version`, '{run_id}' AS `run_id`, '{served_at}' AS `served_at`"


def table_statement(table: str, select: str, columns: Sequence[str], run_id: str, served_at: str) -> str:
    """Return the ``CREATE OR REPLACE TABLE`` that materializes ``select`` (a view-reading query) as ``table``.

    ``columns`` are the monitor's own columns; the audit columns follow them.
    """
    own = ", ".join(f"`{c}`" for c in columns)
    return f"CREATE OR REPLACE TABLE {table} AS\nSELECT {own}, {audit_select(run_id, served_at)} FROM (\n{select}\n) s"


def contract(columns: Mapping[str, Sequence[str]]) -> dict[str, tuple[str, ...]]:
    """Return a monitor's serving contract: its columns per table, audit columns included."""
    return {kind: (*cols, *AUDIT_COLUMNS) for kind, cols in columns.items()}


__all__ = [
    "ALERTS",
    "AUDIT_COLUMNS",
    "INCIDENTS",
    "KINDS",
    "SERIES_INDEX",
    "SERVING_VERSION",
    "STATUS",
    "audit_select",
    "contract",
    "table_statement",
]
