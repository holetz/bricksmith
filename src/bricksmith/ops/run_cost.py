"""The run cost check: alert when a run's measured cost passes its declared ceiling or its estimate by a factor.

The measured cost comes from the caller (the Costs source or a usage provider); this module never queries billing.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from bricksmith.ops.notify import AlertEvent

if TYPE_CHECKING:
    from bricksmith.ops.budgets import Budgets

RUN_COST_CEILING = "run_cost_ceiling"
RUN_COST_OVER_ESTIMATE = "run_cost_over_estimate"


def check_run_cost(
    measured: float, budgets: Budgets, *, estimate: float | None = None, subject: str = "run", run_id: str = ""
) -> tuple[AlertEvent, ...]:
    """Return the alerts ``measured`` raises: above ``max_run_cost``, and above ``estimate`` times the factor."""
    alerts: list[AlertEvent] = []
    ceiling = budgets.max_run_cost
    if ceiling is not None and measured > ceiling:
        alerts.append(
            AlertEvent(
                RUN_COST_CEILING, subject, f"run cost {measured:g} exceeds the declared ceiling {ceiling:g}",
                "critical", run_id=run_id, details={"measured": measured, "ceiling": ceiling},
            )
        )  # fmt: skip
    factor = budgets.run_cost_alert_factor
    if estimate is not None and estimate > 0 and measured > estimate * factor:
        alerts.append(
            AlertEvent(
                RUN_COST_OVER_ESTIMATE, subject,
                f"run cost {measured:g} exceeds the estimate {estimate:g} by more than a factor of {factor:g}",
                "warning", run_id=run_id, details={"measured": measured, "estimate": estimate, "factor": factor},
            )
        )  # fmt: skip
    return tuple(alerts)


__all__ = ["RUN_COST_CEILING", "RUN_COST_OVER_ESTIMATE", "check_run_cost"]
