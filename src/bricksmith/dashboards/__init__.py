"""Dashboards as code: declare an AI/BI dashboard in Python, check it against its datasets and render it.

Standard library only; the bundle resource (:mod:`bricksmith.dashboards.bundle`) imports ``databricks-bundles`` lazily.
"""

from typing import TYPE_CHECKING

from bricksmith._lazy import lazy_exports

if TYPE_CHECKING:
    from bricksmith.dashboards.model import Chart, Counter, Dashboard, Dataset, Filter, Page, Place, Table, Text
    from bricksmith.dashboards.render import check, reads, render, to_json
    from bricksmith.dashboards.targets import DashboardTarget, resolve_target, target_dashboard_resources

__all__ = [
    "Chart",
    "Counter",
    "Dashboard",
    "DashboardTarget",
    "Dataset",
    "Filter",
    "Page",
    "Place",
    "Table",
    "Text",
    "check",
    "reads",
    "render",
    "resolve_target",
    "target_dashboard_resources",
    "to_json",
]

__getattr__, __dir__ = lazy_exports(
    __name__,
    {
        "Chart": ".model",
        "Counter": ".model",
        "Dashboard": ".model",
        "DashboardTarget": ".targets",
        "Dataset": ".model",
        "Filter": ".model",
        "Page": ".model",
        "Place": ".model",
        "Table": ".model",
        "Text": ".model",
        "check": ".render",
        "reads": ".render",
        "render": ".render",
        "resolve_target": ".targets",
        "target_dashboard_resources": ".targets",
        "to_json": ".render",
    },
)
