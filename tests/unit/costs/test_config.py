"""The ``[costs]`` table: defaults, validation and the budget that falls back to ``[ops.budgets]``."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from bricksmith.costs.config import CostsConfig, load_costs_config, parse_costs_config
from bricksmith.errors import ValidationError

if TYPE_CHECKING:
    from pathlib import Path


def test_an_empty_table_gives_the_defaults() -> None:
    config = parse_costs_config({})
    assert config == CostsConfig()
    assert (config.unattributed_max_share, config.waste_max_share, config.anomaly_k) == (0.10, 0.05, 4.0)
    assert (config.baseline_days, config.recent_days, config.billing_lag_days, config.top) == (28, 3, 1, 5)


def test_every_key_is_read() -> None:
    config = parse_costs_config({
        "table": "analytics.ops.project_costs",
        "wasted_table": "analytics.ops.wasted",
        "unattributed_max_share": 0.2,
        "waste_max_share": 0.1,
        "anomaly_k": 3,
        "baseline_days": 14,
        "recent_days": 2,
        "min_days": 7,
        "min_amount": 5,
        "billing_lag_days": 0,
        "window_days": 10,
        "top": 3,
        "budgets": {"monthly_cost": 350.0, "job:load_orders": 80},
    })  # fmt: skip
    assert config.table == "analytics.ops.project_costs"
    assert (config.anomaly_k, config.billing_lag_days, config.top) == (3.0, 0, 3)
    assert config.budgets == {"monthly_cost": 350.0, "job:load_orders": 80.0}


@pytest.mark.parametrize(
    ("table", "message"),
    [
        ({"nope": 1}, "unknown keys nope"),
        ({"unattributed_max_share": 1.5}, "share between 0 and 1"),
        ({"waste_max_share": -0.1}, "must be not negative"),
        ({"anomaly_k": 0}, "must be positive"),
        ({"recent_days": 0}, "integer of at least 1"),
        ({"top": True}, "integer of at least 1"),
        ({"table": "a b"}, "must be a table name"),
        ({"budgets": {"monthly_cost": 0}}, "must be positive"),
        ({"budgets": []}, "budgets must be a table"),
    ],
)
def test_a_malformed_table_is_refused(table: dict, message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        parse_costs_config(table)


def test_the_project_budget_falls_back_to_ops_and_the_costs_table_wins() -> None:
    assert parse_costs_config({}, ops_monthly_cost=200.0).budgets == {"monthly_cost": 200.0}
    declared = parse_costs_config({"budgets": {"monthly_cost": 350.0}}, ops_monthly_cost=200.0)
    assert declared.budgets == {"monthly_cost": 350.0}


def test_the_configuration_loads_from_bricksmith_toml(tmp_path: Path) -> None:
    (tmp_path / "bricksmith.toml").write_text(
        '[ops.budgets]\nmax_monthly_cost = 200.0\n\n[costs]\ntable = "c.s.t"\nwaste_max_share = 0.2\n', encoding="utf-8"
    )
    config = load_costs_config(tmp_path)
    assert (config.table, config.waste_max_share, config.budgets) == ("c.s.t", 0.2, {"monthly_cost": 200.0})
    assert load_costs_config(tmp_path / "missing") == CostsConfig()
