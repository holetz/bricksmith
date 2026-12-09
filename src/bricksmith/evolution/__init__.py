"""Schema evolution and maintenance: a Spark-free model, diff and planner, and a thin Spark/Delta adapter."""

from typing import TYPE_CHECKING

from bricksmith._lazy import lazy_exports

if TYPE_CHECKING:
    from bricksmith.evolution.apply import MigrationResult, apply_plan, migrate, read_live
    from bricksmith.evolution.declaration import Declaration, load_declaration, parse_declaration
    from bricksmith.evolution.diff import Change, diff_schemas
    from bricksmith.evolution.errors import (
        MigrationBlockedError,
        MigrationVerificationError,
        SchemaSpecError,
        StaleMigrationError,
    )
    from bricksmith.evolution.guard import GuardReport, Violation, guard, load_consumers
    from bricksmith.evolution.maintenance import (
        MaintenancePlan,
        MaintenanceSpec,
        parse_maintenance,
        plan_maintenance,
        run_maintenance,
    )
    from bricksmith.evolution.model import TableSchema, schema_from_spark
    from bricksmith.evolution.planner import EvolutionPolicy, MigrationPlan, Operation, parse_policy, plan_migration
    from bricksmith.evolution.types import compare_types, parse_type

__all__ = [
    "Change",
    "Declaration",
    "EvolutionPolicy",
    "GuardReport",
    "MaintenancePlan",
    "MaintenanceSpec",
    "MigrationBlockedError",
    "MigrationPlan",
    "MigrationResult",
    "MigrationVerificationError",
    "Operation",
    "SchemaSpecError",
    "StaleMigrationError",
    "TableSchema",
    "Violation",
    "apply_plan",
    "compare_types",
    "diff_schemas",
    "guard",
    "load_consumers",
    "load_declaration",
    "migrate",
    "parse_declaration",
    "parse_maintenance",
    "parse_policy",
    "parse_type",
    "plan_maintenance",
    "plan_migration",
    "read_live",
    "run_maintenance",
    "schema_from_spark",
]

__getattr__, __dir__ = lazy_exports(
    __name__,
    {
        "Change": ".diff",
        "Declaration": ".declaration",
        "EvolutionPolicy": ".planner",
        "GuardReport": ".guard",
        "MaintenancePlan": ".maintenance",
        "MaintenanceSpec": ".maintenance",
        "MigrationBlockedError": ".errors",
        "MigrationPlan": ".planner",
        "MigrationResult": ".apply",
        "MigrationVerificationError": ".errors",
        "Operation": ".planner",
        "SchemaSpecError": ".errors",
        "StaleMigrationError": ".errors",
        "TableSchema": ".model",
        "Violation": ".guard",
        "apply_plan": ".apply",
        "compare_types": ".types",
        "diff_schemas": ".diff",
        "guard": ".guard",
        "load_consumers": ".guard",
        "load_declaration": ".declaration",
        "migrate": ".apply",
        "parse_declaration": ".declaration",
        "parse_maintenance": ".maintenance",
        "parse_policy": ".planner",
        "parse_type": ".types",
        "plan_maintenance": ".maintenance",
        "plan_migration": ".planner",
        "read_live": ".apply",
        "run_maintenance": ".maintenance",
        "schema_from_spark": ".model",
    },
)
