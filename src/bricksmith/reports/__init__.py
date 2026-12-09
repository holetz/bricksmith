"""Self-contained HTML reports with a sensitive-column barrier; standard library plus the registry, offline.

A :class:`Report` of tables and charts binds every column and series to registry columns. :func:`check_report`
refuses a source classified sensitive (or unclassified, or unknown to the registry) unless a recorded
:class:`Decision` covers it, and :func:`render_report` / :func:`write_report` build one HTML file with inline CSS
and SVG, no script and no external asset, only after the barrier passes.
"""

from typing import TYPE_CHECKING

from bricksmith._lazy import lazy_exports

if TYPE_CHECKING:
    from bricksmith.reports.barrier import (
        DEFAULT_SENSITIVE_LEVELS,
        Decision,
        Finding,
        ReportRefused,
        check_report,
        load_decisions,
        parse_decisions,
    )
    from bricksmith.reports.model import Chart, Column, Report, Series, Table
    from bricksmith.reports.render import render_report, write_report

__all__ = [
    "DEFAULT_SENSITIVE_LEVELS",
    "Chart",
    "Column",
    "Decision",
    "Finding",
    "Report",
    "ReportRefused",
    "Series",
    "Table",
    "check_report",
    "load_decisions",
    "parse_decisions",
    "render_report",
    "write_report",
]

__getattr__, __dir__ = lazy_exports(
    __name__,
    {
        "Chart": ".model",
        "Column": ".model",
        "DEFAULT_SENSITIVE_LEVELS": ".barrier",
        "Decision": ".barrier",
        "Finding": ".barrier",
        "Report": ".model",
        "ReportRefused": ".barrier",
        "Series": ".model",
        "Table": ".model",
        "check_report": ".barrier",
        "load_decisions": ".barrier",
        "parse_decisions": ".barrier",
        "render_report": ".render",
        "write_report": ".render",
    },
)
