"""Data and model monitoring: versioned bin references, PSI/CSI, discrimination, calibration and alert rules.

Computation is separate from persistence. ``measure`` works on lists of mappings (pure Python) or Spark
DataFrames (aggregated remotely) with identical results; inside a project, ordinary ``monitor`` tasks write
the results (see ``bricksmith.monitor.persist``). The root import is light: Spark loads where it is used.
"""

from typing import TYPE_CHECKING

from bricksmith._lazy import lazy_exports
from bricksmith.monitor.adapter import measure

if TYPE_CHECKING:
    from bricksmith.monitor.adapter import MonitorReport, fit_reference, monitor_frames
    from bricksmith.monitor.alerts import Evaluation, alert_events, evaluate
    from bricksmith.monitor.bins import BinSpec
    from bricksmith.monitor.errors import MonitorError
    from bricksmith.monitor.measure import Measurement, Summary
    from bricksmith.monitor.persist import evaluate_stored, load_reference, measurement_rows, reference_row, to_frame
    from bricksmith.monitor.reference import AlertRule, Reference, resolve_window

__all__ = [
    "AlertRule",
    "BinSpec",
    "Evaluation",
    "Measurement",
    "MonitorError",
    "MonitorReport",
    "Reference",
    "Summary",
    "alert_events",
    "evaluate",
    "evaluate_stored",
    "fit_reference",
    "load_reference",
    "measure",
    "measurement_rows",
    "monitor_frames",
    "reference_row",
    "resolve_window",
    "to_frame",
]

__getattr__, __dir__ = lazy_exports(
    __name__,
    {
        "AlertRule": ".reference",
        "BinSpec": ".bins",
        "Evaluation": ".alerts",
        "Measurement": ".measure",
        "MonitorError": ".errors",
        "MonitorReport": ".adapter",
        "Reference": ".reference",
        "Summary": ".measure",
        "alert_events": ".alerts",
        "evaluate": ".alerts",
        "evaluate_stored": ".persist",
        "fit_reference": ".adapter",
        "load_reference": ".persist",
        "measurement_rows": ".persist",
        "monitor_frames": ".adapter",
        "reference_row": ".persist",
        "resolve_window": ".reference",
        "to_frame": ".persist",
    },
)
