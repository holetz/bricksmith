"""The model monitoring serving tables: the governance views' answers, materialized small at the end of each run.

``<prefix>serving_status`` (each model's latest monitoring period with its worst light and open alerts),
``<prefix>serving_alerts`` (open alerts with their latest action), ``<prefix>serving_series_index`` (one row per series
with its extent and latest light) and ``<prefix>serving_incidents`` (alerts per model and opening period). Each is
selected from the views that trust finished runs, so counts equal the views'. Columns: :data:`SERVING_COLUMNS`.
"""

from __future__ import annotations

from bricksmith.monitor.model.tables import ALERTS as ALERTS_TABLE
from bricksmith.monitor.model.tables import SCHEMAS, _latest_alerts, table_name, view_statements
from bricksmith.monitor.serving import ALERTS, INCIDENTS, SERIES_INDEX, STATUS, contract, table_statement

_STATUS_COLUMNS = (
    "model", "model_version", "monitoring_period", "period_date", "light_rank", "light", "red", "yellow", "errors",
    "row_count", "open_alerts",
)  # fmt: skip
_SERIES_COLUMNS = (
    "model", "segment", "column", "metric", "family", "points", "first_period", "latest_period", "latest_light",
)  # fmt: skip
_INCIDENT_COLUMNS = (
    "model", "period", "alerts", "open_alerts", "critical_alerts", "severity", "severity_rank", "metrics",
    "last_update",
)  # fmt: skip
#: The columns of the serving tables (the monitor's own, then ``serving_version``, ``run_id`` and ``served_at``).
SERVING_COLUMNS: dict[str, tuple[str, ...]] = contract(
    {
        STATUS: _STATUS_COLUMNS,
        # the alert's own run_id is the serving stamp's run_id: a table cannot carry the name twice
        ALERTS: tuple(c for c in SCHEMAS[ALERTS_TABLE] if c != "run_id"),
        SERIES_INDEX: _SERIES_COLUMNS,
        INCIDENTS: _INCIDENT_COLUMNS,
    }
)
_OWN = {kind: columns[:-3] for kind, columns in SERVING_COLUMNS.items()}
#: The views the serving selects read (the other governance views are not needed by the app).
_VIEWS = ("latest", "model_status", "open_alerts")


def _selects(scope: str, prefix: str) -> dict[str, str]:
    def view(name: str) -> str:
        return table_name(scope, prefix, name)

    alerts = ", ".join(f"`{c}`" for c in _OWN[ALERTS])
    status = ", ".join(f"s.`{c}`" for c in _STATUS_COLUMNS[:-1])
    return {
        STATUS: (
            f"SELECT {status}, coalesce(o.open_alerts, 0) AS open_alerts\n"  # noqa: S608 - names checked by table_name
            f"FROM {view('model_status')} s\n"
            f"JOIN (SELECT model, max(monitoring_period) AS monitoring_period FROM {view('model_status')}\n"
            f"      GROUP BY model) m ON s.model = m.model AND s.monitoring_period = m.monitoring_period\n"
            f"LEFT JOIN (SELECT model, count(*) AS open_alerts FROM {view('open_alerts')} GROUP BY model) o\n"
            f"  ON o.model = s.model"
        ),
        ALERTS: f"SELECT {alerts} FROM {view('open_alerts')}",  # noqa: S608
        SERIES_INDEX: (
            "SELECT model, segment, `column`, metric, max(family) AS family, count(*) AS points,\n"
            "  min(monitoring_period) AS first_period, max(monitoring_period) AS latest_period,\n"
            "  max_by(light, monitoring_period) AS latest_light\n"
            f"FROM {view('latest')} GROUP BY model, segment, `column`, metric"
        ),
        INCIDENTS: (
            "SELECT model, opened_period AS period, count(*) AS alerts,\n"
            "  sum(CASE WHEN coalesce(state, 'open') = 'open' THEN 1 ELSE 0 END) AS open_alerts,\n"
            "  sum(CASE WHEN severity = 'critical' THEN 1 ELSE 0 END) AS critical_alerts,\n"
            "  CASE max(severity_rank) WHEN 2 THEN 'critical' ELSE 'warning' END AS severity,\n"
            "  max(severity_rank) AS severity_rank, count(DISTINCT metric) AS metrics,\n"
            "  max(created_at) AS last_update\n"
            f"FROM ({_latest_alerts(scope, prefix)}) a GROUP BY model, opened_period"
        ),
    }


def serving_statements(scope: str, prefix: str, run_id: str, served_at: str) -> list[str]:
    """Return the statements that end a run: the views the tables read, then the four serving tables.

    Every statement is ``CREATE OR REPLACE``, so a rerun is idempotent and the views need not be declared apart.
    """
    heads = {table_name(scope, prefix, name) for name in _VIEWS}
    views = [s for s in view_statements(scope, prefix) if s.split(" AS", 1)[0].rsplit(" ", 1)[-1] in heads]
    return [
        *views,
        *(
            table_statement(table_name(scope, prefix, kind), select, _OWN[kind], run_id, served_at)
            for kind, select in _selects(scope, prefix).items()
        ),
    ]


__all__ = ["SERVING_COLUMNS", "serving_statements"]
