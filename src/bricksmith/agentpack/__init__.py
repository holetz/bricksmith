"""The agent pack: router skills over the public CLI, the lint that keeps them honest and their install."""

from typing import TYPE_CHECKING

from bricksmith._lazy import lazy_exports

if TYPE_CHECKING:
    from bricksmith.agentpack.budget import check_budgets, measure_catalog, measure_pack, shipped_catalog
    from bricksmith.agentpack.guardrails import INVENTORY, Guardrail, check_guardrails, find_hooks, payload_roots
    from bricksmith.agentpack.install import HARNESSES, InstallPlan, apply_install, discover, plan_install
    from bricksmith.agentpack.lint import Finding, LintReport, lint_pack, shipped_pack

__all__ = [
    "HARNESSES",
    "INVENTORY",
    "Finding",
    "Guardrail",
    "InstallPlan",
    "LintReport",
    "apply_install",
    "check_budgets",
    "check_guardrails",
    "discover",
    "find_hooks",
    "lint_pack",
    "measure_catalog",
    "measure_pack",
    "payload_roots",
    "plan_install",
    "shipped_catalog",
    "shipped_pack",
]

__getattr__, __dir__ = lazy_exports(
    __name__,
    {
        "Finding": ".lint",
        "Guardrail": ".guardrails",
        "HARNESSES": ".install",
        "INVENTORY": ".guardrails",
        "InstallPlan": ".install",
        "LintReport": ".lint",
        "apply_install": ".install",
        "check_budgets": ".budget",
        "check_guardrails": ".guardrails",
        "discover": ".install",
        "find_hooks": ".guardrails",
        "lint_pack": ".lint",
        "measure_catalog": ".budget",
        "measure_pack": ".budget",
        "payload_roots": ".guardrails",
        "plan_install": ".install",
        "shipped_catalog": ".budget",
        "shipped_pack": ".lint",
    },
)
