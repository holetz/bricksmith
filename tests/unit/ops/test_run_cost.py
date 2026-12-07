"""Alerts for a run whose measured cost passes the declared ceiling or its estimate by the factor."""

from __future__ import annotations

from bricksmith.ops.budgets import Budgets
from bricksmith.ops.run_cost import RUN_COST_CEILING, RUN_COST_OVER_ESTIMATE, check_run_cost


def test_no_ceiling_and_no_estimate_raise_nothing() -> None:
    assert check_run_cost(1000.0, Budgets()) == ()


def test_exceeding_the_ceiling_alerts() -> None:
    alerts = check_run_cost(55.0, Budgets(max_run_cost=50.0), subject="job-1", run_id="r1")
    assert [(a.kind, a.severity, a.subject, a.run_id) for a in alerts] == [
        (RUN_COST_CEILING, "critical", "job-1", "r1")
    ]
    assert check_run_cost(50.0, Budgets(max_run_cost=50.0)) == ()


def test_exceeding_the_estimate_by_the_factor_alerts() -> None:
    budgets = Budgets(run_cost_alert_factor=2.0)
    assert check_run_cost(20.0, budgets, estimate=10.0) == ()
    alerts = check_run_cost(21.0, budgets, estimate=10.0)
    assert [a.kind for a in alerts] == [RUN_COST_OVER_ESTIMATE]
    assert alerts[0].details["factor"] == 2.0


def test_both_limits_raise_their_own_alert() -> None:
    alerts = check_run_cost(100.0, Budgets(max_run_cost=50.0), estimate=10.0)
    assert [a.kind for a in alerts] == [RUN_COST_CEILING, RUN_COST_OVER_ESTIMATE]
    assert len({a.dedup_key for a in alerts}) == 2
