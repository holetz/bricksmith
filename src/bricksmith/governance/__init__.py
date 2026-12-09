"""Governance: declared tags, grants and metadata, reconciled for managed resources and audited by state."""

from typing import TYPE_CHECKING

from bricksmith._lazy import lazy_exports

if TYPE_CHECKING:
    from bricksmith.governance.adapter import ApplyResult, apply_plan, read_live, read_resource, redact, spark_runner
    from bricksmith.governance.config import (
        GovernanceConfig,
        GrantDecl,
        PolicyHook,
        PolicyOutput,
        PolicyRule,
        PrincipalRef,
        ResourceDecl,
        desired_state,
        load_config,
        parse_config,
        resolve_principal,
    )
    from bricksmith.governance.errors import GovernanceConfigError, PrincipalMappingError
    from bricksmith.governance.model import Control, DesiredState, LiveResource, ResolvedResource
    from bricksmith.governance.planner import (
        Comparison,
        ControlAudit,
        External,
        GovernanceAudit,
        GovernancePlan,
        Operation,
        audit_governance,
        compare,
        plan_governance,
    )
    from bricksmith.governance.report import governance_findings, governance_report

__all__ = [
    "ApplyResult",
    "Comparison",
    "Control",
    "ControlAudit",
    "DesiredState",
    "External",
    "GovernanceAudit",
    "GovernanceConfig",
    "GovernanceConfigError",
    "GovernancePlan",
    "GrantDecl",
    "LiveResource",
    "Operation",
    "PolicyHook",
    "PolicyOutput",
    "PolicyRule",
    "PrincipalMappingError",
    "PrincipalRef",
    "ResolvedResource",
    "ResourceDecl",
    "apply_plan",
    "audit_governance",
    "compare",
    "desired_state",
    "governance_findings",
    "governance_report",
    "load_config",
    "parse_config",
    "plan_governance",
    "read_live",
    "read_resource",
    "redact",
    "resolve_principal",
    "spark_runner",
]

__getattr__, __dir__ = lazy_exports(
    __name__,
    {
        "ApplyResult": ".adapter",
        "Comparison": ".planner",
        "Control": ".model",
        "ControlAudit": ".planner",
        "DesiredState": ".model",
        "External": ".planner",
        "GovernanceAudit": ".planner",
        "GovernanceConfig": ".config",
        "GovernanceConfigError": ".errors",
        "GovernancePlan": ".planner",
        "GrantDecl": ".config",
        "LiveResource": ".model",
        "Operation": ".planner",
        "PolicyHook": ".config",
        "PolicyOutput": ".config",
        "PolicyRule": ".config",
        "PrincipalMappingError": ".errors",
        "PrincipalRef": ".config",
        "ResolvedResource": ".model",
        "ResourceDecl": ".config",
        "apply_plan": ".adapter",
        "audit_governance": ".planner",
        "compare": ".planner",
        "desired_state": ".config",
        "governance_findings": ".report",
        "governance_report": ".report",
        "load_config": ".config",
        "parse_config": ".config",
        "plan_governance": ".planner",
        "read_live": ".adapter",
        "read_resource": ".adapter",
        "redact": ".adapter",
        "resolve_principal": ".config",
        "spark_runner": ".adapter",
    },
)
