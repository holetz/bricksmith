"""The portal statements are built from the shared billing module."""

from __future__ import annotations

from bricksmith.portal.costs import WAREHOUSE_SQL, daily_sql, names_sql, wasted_sql


def test_the_statements_use_the_shared_priced_usage_join() -> None:
    from bricksmith.billing import tables  # noqa: PLC0415
    from bricksmith.billing.pricing import priced_usage  # noqa: PLC0415

    part = priced_usage(since_param="since")
    for statement in (daily_sql(1), wasted_sql(1), WAREHOUSE_SQL):
        assert part.from_clause in statement
        assert "u.usage_unit = p.usage_unit" in statement
        assert part.money in statement
    assert tables.JOBS in names_sql(1)
    assert tables.JOB_RUN_TIMELINE in wasted_sql(1)


def test_budget_state_is_the_one_forecast_rule_of_the_checks_module() -> None:
    from bricksmith.costs import checks  # noqa: PLC0415
    from bricksmith.portal import costs  # noqa: PLC0415

    assert costs.budget_state is checks.budget_state
