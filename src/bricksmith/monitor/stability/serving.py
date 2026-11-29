"""The stability serving tables: the dashboard views' answers, materialized small at the end of each run.

``<prefix>serving_status`` (one row per dataset), ``<prefix>serving_alerts`` (open alerts with their latest action),
``<prefix>serving_series_index`` (one row per series with its extent and latest status) and
``<prefix>serving_incidents`` (alerts per dataset and opening period). Each is selected from the matching view, so
counts equal the views'. Columns: :data:`SERVING_COLUMNS`, the contract the app reads against.
"""

from __future__ import annotations

from bricksmith.monitor.serving import ALERTS, INCIDENTS, SERIES_INDEX, STATUS, contract, table_statement
from bricksmith.monitor.stability.tables import VIEW_COLUMNS, table_name, view_statements

_ALERT_COLUMNS = (*VIEW_COLUMNS["open_alerts"], "metric", "column", "last_period", "opened_period", "last_value")
_SERIES_COLUMNS = (
    "dataset", "version", "segment", "segment_label", "column", "metric", "points", "first_period", "latest_period",
    "latest_status",
)  # fmt: skip
#: The columns of the serving tables (the monitor's own, then ``serving_version``, ``run_id`` and ``served_at``).
SERVING_COLUMNS: dict[str, tuple[str, ...]] = contract(
    {
        STATUS: VIEW_COLUMNS["datasets"],
        ALERTS: _ALERT_COLUMNS,
        SERIES_INDEX: _SERIES_COLUMNS,
        INCIDENTS: VIEW_COLUMNS["incidents"],
    }
)
_OWN = {kind: columns[:-3] for kind, columns in SERVING_COLUMNS.items()}


def _selects(scope: str, prefix: str) -> dict[str, str]:
    def view(name: str) -> str:
        return table_name(scope, prefix, name)

    columns = {kind: ", ".join(f"`{c}`" for c in own) for kind, own in _OWN.items() if kind != SERIES_INDEX}
    return {
        STATUS: f"SELECT {columns[STATUS]} FROM {view('datasets')}",  # noqa: S608 - names checked by table_name
        ALERTS: f"SELECT {columns[ALERTS]} FROM {view('open_alerts')}",  # noqa: S608
        SERIES_INDEX: (
            "SELECT dataset, version, segment, max(segment_label) AS segment_label, `column`, metric,\n"
            "  count(*) AS points, min(period) AS first_period, max(period) AS latest_period,\n"
            "  max_by(status, period) AS latest_status\n"
            f"FROM {view('series')} GROUP BY dataset, version, segment, `column`, metric"
        ),
        INCIDENTS: f"SELECT {columns[INCIDENTS]} FROM {view('incidents')}",  # noqa: S608
    }


def serving_statements(scope: str, prefix: str, run_id: str, served_at: str) -> list[str]:
    """Return the statements that end a run: the dashboard views the tables read, then the four serving tables.

    Every statement is ``CREATE OR REPLACE``, so a rerun is idempotent and the views need not be declared apart.
    """
    selects = _selects(scope, prefix)
    return [
        *view_statements(scope, prefix),
        *(
            table_statement(table_name(scope, prefix, kind), select, _OWN[kind], run_id, served_at)
            for kind, select in selects.items()
        ),
    ]


__all__ = ["SERVING_COLUMNS", "serving_statements"]
