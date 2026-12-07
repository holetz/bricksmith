"""The per-run cost ceiling and its alert factor in ``[ops.budgets]``."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from bricksmith.ops.budgets import DEFAULT_RUN_COST_FACTOR, load_ops_config
from bricksmith.ops.errors import OpsConfigError

if TYPE_CHECKING:
    from pathlib import Path


def _write(root: Path, body: str) -> None:
    (root / "bricksmith.toml").write_text(body, encoding="utf-8")


def test_the_ceiling_is_optional_and_the_factor_has_a_default(tmp_path: Path) -> None:
    budgets = load_ops_config(tmp_path).budgets
    assert (budgets.max_run_cost, budgets.run_cost_alert_factor) == (None, DEFAULT_RUN_COST_FACTOR)
    _write(tmp_path, "[ops.budgets]\nmax_run_cost = 40.5\nrun_cost_alert_factor = 2\n")
    budgets = load_ops_config(tmp_path).budgets
    assert (budgets.max_run_cost, budgets.run_cost_alert_factor) == (40.5, 2.0)


@pytest.mark.parametrize("value", ["0", "-1", '"big"', "true"])
def test_a_bad_ceiling_is_refused(tmp_path: Path, value: str) -> None:
    _write(tmp_path, f"[ops.budgets]\nmax_run_cost = {value}\n")
    with pytest.raises(OpsConfigError, match="positive number"):
        load_ops_config(tmp_path)


def test_a_factor_that_cannot_exceed_the_estimate_is_refused(tmp_path: Path) -> None:
    _write(tmp_path, "[ops.budgets]\nrun_cost_alert_factor = 1\n")
    with pytest.raises(OpsConfigError, match="greater than 1"):
        load_ops_config(tmp_path)
