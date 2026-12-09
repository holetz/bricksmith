"""Data stability: watch a table period by period against a baseline, declared on the task that writes it.

A task derives from ``StabilityMonitor`` (``stability_period``, ...); the plan lists the stability tables as
declared targets, and the runner profiles the written output, judges it with traffic lights, a trend check
and persistence alerts, writes the results and applies the declared gate (warn by default, or fail the task).
The engine also runs on any rows or DataFrame through :func:`check`. Spark loads only where it is used.
"""

from typing import TYPE_CHECKING

from bricksmith._lazy import lazy_exports

if TYPE_CHECKING:
    from bricksmith.monitor.stability.backtest import BacktestReport, backtest
    from bricksmith.monitor.stability.config import Baseline, Gate, StabilityConfig, parse_config, parse_declarations
    from bricksmith.monitor.stability.engine import CheckResult, MemoryStore, Outcome, StabilityGateError, Store, check
    from bricksmith.monitor.stability.tables import KEYS, SCHEMAS, view_statements

__all__ = [
    "KEYS",
    "SCHEMAS",
    "BacktestReport",
    "Baseline",
    "CheckResult",
    "Gate",
    "MemoryStore",
    "Outcome",
    "StabilityConfig",
    "StabilityGateError",
    "Store",
    "backtest",
    "check",
    "parse_config",
    "parse_declarations",
    "view_statements",
]

__getattr__, __dir__ = lazy_exports(
    __name__,
    {
        "BacktestReport": ".backtest",
        "Baseline": ".config",
        "CheckResult": ".engine",
        "Gate": ".config",
        "KEYS": ".tables",
        "MemoryStore": ".engine",
        "Outcome": ".engine",
        "SCHEMAS": ".tables",
        "StabilityConfig": ".config",
        "StabilityGateError": ".engine",
        "Store": ".engine",
        "backtest": ".backtest",
        "check": ".engine",
        "parse_config": ".config",
        "parse_declarations": ".config",
        "view_statements": ".tables",
    },
)
