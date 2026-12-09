"""Inspectable plans: selection, closure, effects per task, authorization and validation."""

from typing import TYPE_CHECKING

from bricksmith._lazy import lazy_exports

if TYPE_CHECKING:
    from bricksmith.plan.build import (
        build_batch_plan,
        build_plan,
        check_authorization,
        declared_operations,
        graph_fingerprint,
        plan_again,
        validate_plan,
    )
    from bricksmith.plan.fallback import (
        StaticInspector,
        TableInspector,
        WorkspaceInspector,
        fallback_candidates,
        resolve_read_fallback,
    )
    from bricksmith.plan.model import (
        PLAN_VERSION,
        Authorization,
        Issue,
        Plan,
        PlanEntry,
        ReadBinding,
        Selection,
        Target,
    )

__all__ = [
    "PLAN_VERSION",
    "Authorization",
    "Issue",
    "Plan",
    "PlanEntry",
    "ReadBinding",
    "Selection",
    "StaticInspector",
    "TableInspector",
    "Target",
    "WorkspaceInspector",
    "build_batch_plan",
    "build_plan",
    "check_authorization",
    "declared_operations",
    "fallback_candidates",
    "graph_fingerprint",
    "plan_again",
    "resolve_read_fallback",
    "validate_plan",
]

__getattr__, __dir__ = lazy_exports(
    __name__,
    {
        "Authorization": ".model",
        "Issue": ".model",
        "PLAN_VERSION": ".model",
        "Plan": ".model",
        "PlanEntry": ".model",
        "ReadBinding": ".model",
        "Selection": ".model",
        "StaticInspector": ".fallback",
        "TableInspector": ".fallback",
        "Target": ".model",
        "WorkspaceInspector": ".fallback",
        "build_batch_plan": ".build",
        "build_plan": ".build",
        "check_authorization": ".build",
        "declared_operations": ".build",
        "fallback_candidates": ".fallback",
        "graph_fingerprint": ".build",
        "plan_again": ".build",
        "resolve_read_fallback": ".fallback",
        "validate_plan": ".build",
    },
)
