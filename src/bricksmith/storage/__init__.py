"""Storage: Spark/Delta table I/O and task write strategies planned offline, executed on Spark."""

from typing import TYPE_CHECKING

from bricksmith._lazy import lazy_exports

if TYPE_CHECKING:
    from bricksmith.storage.errors import EmptyInputError, UnsupportedError, WriteCheckError, WriteSpecError
    from bricksmith.storage.history import current_version, plan_restore, plan_retention, run_plan, table_history
    from bricksmith.storage.plan import Step, WritePlan, ensure_authorized, plan_write, scd2_invariant_steps
    from bricksmith.storage.provenance import WriteProvenance, read_all, read_provenance
    from bricksmith.storage.registry_sync import apply_registry_metadata, plan_registry_metadata
    from bricksmith.storage.scd2 import scd2_violations
    from bricksmith.storage.spark import HookEvent, SparkTableIO, WriteResult
    from bricksmith.storage.spec import STRATEGIES, Window, WriteSpec, parse_write_spec

__all__ = [
    "STRATEGIES",
    "EmptyInputError",
    "HookEvent",
    "SparkTableIO",
    "Step",
    "UnsupportedError",
    "Window",
    "WriteCheckError",
    "WritePlan",
    "WriteProvenance",
    "WriteResult",
    "WriteSpec",
    "WriteSpecError",
    "apply_registry_metadata",
    "current_version",
    "ensure_authorized",
    "parse_write_spec",
    "plan_registry_metadata",
    "plan_restore",
    "plan_retention",
    "plan_write",
    "read_all",
    "read_provenance",
    "run_plan",
    "scd2_invariant_steps",
    "scd2_violations",
    "table_history",
]

__getattr__, __dir__ = lazy_exports(
    __name__,
    {
        "EmptyInputError": ".errors",
        "HookEvent": ".spark",
        "STRATEGIES": ".spec",
        "SparkTableIO": ".spark",
        "Step": ".plan",
        "UnsupportedError": ".errors",
        "Window": ".spec",
        "WriteCheckError": ".errors",
        "WritePlan": ".plan",
        "WriteProvenance": ".provenance",
        "WriteResult": ".spark",
        "WriteSpec": ".spec",
        "WriteSpecError": ".errors",
        "apply_registry_metadata": ".registry_sync",
        "current_version": ".history",
        "ensure_authorized": ".plan",
        "parse_write_spec": ".spec",
        "plan_registry_metadata": ".registry_sync",
        "plan_restore": ".history",
        "plan_retention": ".history",
        "plan_write": ".plan",
        "read_all": ".provenance",
        "read_provenance": ".provenance",
        "run_plan": ".history",
        "scd2_invariant_steps": ".plan",
        "scd2_violations": ".scd2",
        "table_history": ".history",
    },
)
