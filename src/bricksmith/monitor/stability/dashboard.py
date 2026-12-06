"""The stability AI/BI (Lakeview) dashboard, declared on :mod:`bricksmith.dashboards`.

:func:`dashboard_definition` returns the structure a ``.lvdash.json`` file holds, as a dict, so nothing generated is
committed and the bundle resource (:mod:`bricksmith.monitor.stability.bundle`) hands it to Databricks directly.
Datasets select unqualified view and table names: the catalog and schema come from the dashboard's own
``dataset_catalog`` / ``dataset_schema`` (or from ``scope`` for a standalone file), so one definition deploys to
every target. Every field a widget reads is checked against the columns its dataset carries when the dashboard is
rendered, the contract shared with :data:`bricksmith.monitor.stability.tables.VIEW_COLUMNS`.
"""

from __future__ import annotations

from typing import Any

from bricksmith.dashboards import Chart, Counter, Dashboard, Dataset, Filter, Page, Place, Table, Text, render
from bricksmith.dashboards.model import GRID_WIDTH
from bricksmith.dashboards.render import LVDASH_VERSION
from bricksmith.monitor.stability.tables import (
    PROFILES,
    RUNS,
    VIEW_COLUMNS,
    table_name,
)

DISPLAY_NAME = "Data stability"
OVERVIEW_NOTE = "Latest period of every dataset: status, red and yellow results."
_SUM = "SUM"

#: dataset name -> (view or table suffix, columns it selects, optional WHERE clause)
_DATASETS: dict[str, tuple[str, tuple[str, ...], str]] = {
    "datasets": ("datasets", VIEW_COLUMNS["datasets"], ""),
    "status": ("dataset_status", VIEW_COLUMNS["dataset_status"], ""),
    "series": ("series", VIEW_COLUMNS["series"], ""),
    "bins": (
        PROFILES,
        ("dataset", "period", "column", "bin_label", "bin_order", "share", "baseline_share", "contribution"),
        "segment = ''",
    ),
    "incidents": ("incidents", VIEW_COLUMNS["incidents"], ""),
    "queue": (
        "open_alerts",
        (*VIEW_COLUMNS["open_alerts"], "metric", "column", "last_period", "opened_period", "last_value"),
        "",
    ),
    "runs": (
        RUNS,
        (
            "run_id",
            "dataset",
            "task_id",
            "status",
            "gate",
            "periods_profiled",
            "red",
            "yellow",
            "open_alerts",
            "started_at",
            "finished_at",
        ),
        "",
    ),
}


def dataset_columns(name: str) -> tuple[str, ...]:
    """Return the columns the dashboard dataset ``name`` carries (its select list)."""
    return _DATASETS[name][1]


def source_name(name: str, prefix: str, scope: str | None) -> str:
    """Return the table or view the dataset ``name`` reads: unqualified, or qualified with ``scope``."""
    suffix = _DATASETS[name][0]
    return table_name(scope, prefix, suffix) if scope else f"{prefix}{suffix}"


def _dataset(name: str) -> Dataset:
    _, columns, where = _DATASETS[name]
    lines = [f"SELECT {', '.join(f'`{c}`' for c in columns)}", f"FROM {{{{{name}}}}}"]
    if where:
        lines.append(f"WHERE {where}")
    return Dataset(name, "\n".join(lines), columns)


def _place(widget: Any, x: int, y: int, width: int, height: int) -> Place:  # noqa: ANN401 - any widget
    return Place(widget, x, y, width, height)


def _filter(name: str, dataset: str, column: str) -> Filter:
    return Filter(dataset, column, name=name)


def _counter(name: str, dataset: str, function: str, column: str, title: str) -> Counter:
    return Counter(dataset, column, title, aggregate=function, name=name)  # type: ignore[arg-type]


def _table(name: str, dataset: str, columns: tuple[str, ...], title: str) -> Table:
    return Table(dataset, columns, title, name=name)


def _chart(  # noqa: PLR0913 - a chart is its axes, series, title and aggregate
    name: str, kind: str, dataset: str, *, x: str, ys: tuple[str, ...], title: str, aggregate: str = ""
) -> Chart:
    return Chart(dataset, x, ys, title, kind=kind, aggregate=aggregate, name=name)  # type: ignore[arg-type]


def _text(name: str, lines: list[str]) -> Text:
    return Text(tuple(lines), name=name)


def _page(name: str, title: str, layout: list[Place]) -> Page:
    return Page(name, title, tuple(layout))


def _overview() -> Page:
    return _page(
        "overview",
        "Overview",
        [
            _place(_text("overview_note", [OVERVIEW_NOTE]), 0, 0, 6, 1),
            _place(_filter("overview_dataset", "datasets", "dataset"), 0, 1, 2, 1),
            _place(_filter("overview_owner", "datasets", "owner"), 2, 1, 2, 1),
            _place(_filter("overview_criticality", "datasets", "criticality"), 4, 1, 2, 1),
            _place(_counter("overview_red", "datasets", "SUM", "red", "Red results"), 0, 2, 2, 2),
            _place(_counter("overview_yellow", "datasets", "SUM", "yellow", "Yellow results"), 2, 2, 2, 2),
            _place(_counter("overview_alerts", "datasets", "SUM", "open_alerts", "Open alerts"), 4, 2, 2, 2),
            _place(
                _chart(
                    "overview_reds",
                    "bar",
                    "status",
                    x="period",
                    ys=("red", "yellow"),
                    title="Red and yellow by period",
                    aggregate=_SUM,
                ),
                0,
                4,
                6,
                4,
            ),
            _place(
                _table(
                    "overview_table",
                    "datasets",
                    (
                        "dataset",
                        "owner",
                        "domain",
                        "criticality",
                        "latest_period",
                        "status",
                        "red",
                        "yellow",
                        "open_alerts",
                        "last_run_at",
                        "gate",
                    ),
                    "Datasets",
                ),
                0,
                8,
                6,
                5,
            ),
        ],
    )


def _series() -> Page:
    return _page(
        "series",
        "Series",
        [
            _place(_filter("series_dataset", "series", "dataset"), 0, 0, 2, 1),
            _place(_filter("series_column", "series", "column"), 2, 0, 2, 1),
            _place(_filter("series_metric", "series", "metric"), 4, 0, 2, 1),
            _place(
                _chart(
                    "series_chart",
                    "line",
                    "series",
                    x="period",
                    ys=("value", "green_limit", "red_limit", "trend_lower", "trend_upper", "trend_expected"),
                    title="Value, limits and trend band",
                ),
                0,
                1,
                6,
                6,
            ),
            _place(
                _table(
                    "series_table",
                    "series",
                    ("period", "segment_label", "column", "metric", "value", "light", "trend_status", "mark", "action"),
                    "Judgments, marks and actions",
                ),
                0,
                7,
                6,
                5,
            ),
        ],
    )


def _bins() -> Page:
    return _page(
        "bins",
        "PSI bins",
        [
            _place(_filter("bins_dataset", "bins", "dataset"), 0, 0, 2, 1),
            _place(_filter("bins_column", "bins", "column"), 2, 0, 2, 1),
            _place(_filter("bins_period", "bins", "period"), 4, 0, 2, 1),
            _place(
                _chart(
                    "bins_share",
                    "bar",
                    "bins",
                    x="bin_label",
                    ys=("share", "baseline_share"),
                    title="Share against baseline",
                ),
                0,
                1,
                3,
                5,
            ),
            _place(
                _chart(
                    "bins_contribution",
                    "bar",
                    "bins",
                    x="bin_label",
                    ys=("contribution",),
                    title="PSI contribution by bin",
                ),
                3,
                1,
                3,
                5,
            ),
        ],
    )


def _alerts() -> Page:
    return _page(
        "alerts",
        "Alerts and actions",
        [
            _place(_filter("alerts_dataset", "queue", "dataset"), 0, 0, 2, 1),
            _place(_counter("alerts_open", "incidents", "SUM", "open_alerts", "Open alerts"), 0, 1, 3, 2),
            _place(_counter("alerts_critical", "incidents", "SUM", "critical_alerts", "Critical alerts"), 3, 1, 3, 2),
            _place(
                _table(
                    "alerts_queue",
                    "queue",
                    ("dataset", "alert_id", "severity", "metric", "column", "effective_state", "action", "message"),
                    "Alerts and actions queue",
                ),
                0,
                3,
                6,
                5,
            ),
            _place(
                _table(
                    "alerts_incidents",
                    "incidents",
                    ("dataset", "period", "alerts", "open_alerts", "critical_alerts", "severity", "metrics"),
                    "Incidents",
                ),
                0,
                8,
                6,
                4,
            ),
        ],
    )


def _runs() -> Page:
    return _page(
        "runs",
        "Runs and cost",
        [
            _place(_filter("runs_dataset", "runs", "dataset"), 0, 0, 2, 1),
            _place(_counter("runs_count", "runs", "COUNT", "run_id", "Runs"), 0, 1, 3, 2),
            _place(_counter("runs_periods", "runs", "SUM", "periods_profiled", "Periods profiled"), 3, 1, 3, 2),
            _place(
                _chart(
                    "runs_profiled",
                    "bar",
                    "runs",
                    x="started_at",
                    ys=("periods_profiled",),
                    title="Periods profiled per run",
                    aggregate=_SUM,
                ),
                0,
                3,
                6,
                4,
            ),
            _place(
                _table(
                    "runs_table",
                    "runs",
                    ("run_id", "dataset", "task_id", "status", "gate", "periods_profiled", "started_at", "finished_at"),
                    "Runs",
                ),
                0,
                7,
                6,
                5,
            ),
        ],
    )


def dataset_names() -> tuple[str, ...]:
    """Return the names of the dashboard datasets, each a ``{{placeholder}}`` for its table or view."""
    return tuple(_DATASETS)


def declaration() -> Dashboard:
    """Return the stability dashboard as a declaration, with ``{{dataset}}`` placeholders for its tables."""
    pages = (_overview(), _series(), _bins(), _alerts(), _runs())
    return Dashboard(tuple(_dataset(name) for name in _DATASETS), pages, display_name=DISPLAY_NAME)


def dashboard_definition(prefix: str = "stability_", scope: str | None = None) -> dict[str, Any]:
    """Return the dashboard (the content of a ``.lvdash.json``) over the stability tables named by ``prefix``.

    Without ``scope`` the datasets name views and tables unqualified, for a dashboard that sets ``dataset_catalog``
    and ``dataset_schema``; with ``scope`` (``catalog.schema``) they are fully qualified, for a standalone file.
    """
    return render(declaration(), {name: source_name(name, prefix, scope) for name in _DATASETS})


def widget_fields(definition: dict[str, Any]) -> list[tuple[str, str, str]]:
    """Return ``(widget, dataset, column)`` for every plain column a widget reads (aggregates are unwrapped)."""
    found: list[tuple[str, str, str]] = []
    for page in definition["pages"]:
        for item in page["layout"]:
            widget = item["widget"]
            for query in widget.get("queries", []):
                body = query["query"]
                for field in body["fields"]:
                    column = (
                        field["expression"].rsplit("`", 2)[-2] if "`" in field["expression"] else field["expression"]
                    )
                    found.append((widget["name"], body["datasetName"], column))
    return found


__all__ = [
    "DISPLAY_NAME",
    "GRID_WIDTH",
    "LVDASH_VERSION",
    "dashboard_definition",
    "dataset_columns",
    "dataset_names",
    "declaration",
    "source_name",
    "widget_fields",
]
