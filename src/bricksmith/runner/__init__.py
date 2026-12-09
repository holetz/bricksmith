"""Plan execution: bounded concurrency, retries, blocking, reports, replay and the deployed entrypoint."""

from typing import TYPE_CHECKING

from bricksmith._lazy import lazy_exports

if TYPE_CHECKING:
    from bricksmith.runner.context import TaskContext
    from bricksmith.runner.entrypoint import run_entrypoint
    from bricksmith.runner.execute import RetryPolicy, apply_plan, run_plan
    from bricksmith.runner.io import ExternalProvider, InMemoryTableIO, TableIO, UnconfiguredTableIO, default_table_io
    from bricksmith.runner.replay import replay_plan
    from bricksmith.runner.report import RunReport, TaskResult

__all__ = [
    "ExternalProvider",
    "InMemoryTableIO",
    "RetryPolicy",
    "RunReport",
    "TableIO",
    "TaskContext",
    "TaskResult",
    "UnconfiguredTableIO",
    "apply_plan",
    "default_table_io",
    "replay_plan",
    "run_entrypoint",
    "run_plan",
]

__getattr__, __dir__ = lazy_exports(
    __name__,
    {
        "ExternalProvider": ".io",
        "InMemoryTableIO": ".io",
        "RetryPolicy": ".execute",
        "RunReport": ".report",
        "TableIO": ".io",
        "TaskContext": ".context",
        "TaskResult": ".report",
        "UnconfiguredTableIO": ".io",
        "apply_plan": ".execute",
        "default_table_io": ".io",
        "replay_plan": ".replay",
        "run_entrypoint": ".entrypoint",
        "run_plan": ".execute",
    },
)
