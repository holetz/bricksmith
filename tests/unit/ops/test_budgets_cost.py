"""The monthly spend keys of ``[ops.budgets]``: positive numbers, optional, kept apart from the run limits."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from bricksmith.ops.budgets import Budgets, load_ops_config
from bricksmith.ops.errors import OpsConfigError

if TYPE_CHECKING:
    from pathlib import Path


def _write(root: Path, body: str) -> None:
    (root / "bricksmith.toml").write_text(body, encoding="utf-8")


def test_the_spend_keys_are_optional_numbers(tmp_path: Path) -> None:
    assert load_ops_config(tmp_path).budgets == Budgets()
    _write(tmp_path, "[ops.budgets]\nmax_concurrency = 2\n")
    assert load_ops_config(tmp_path).budgets.max_monthly_dbus is None
    _write(tmp_path, "[ops.budgets]\nmax_monthly_dbus = 1200\nmax_monthly_cost = 350.5\nmax_scan_bytes = 10\n")
    budgets = load_ops_config(tmp_path).budgets
    assert (budgets.max_monthly_dbus, budgets.max_monthly_cost, budgets.max_scan_bytes) == (1200.0, 350.5, 10)


@pytest.mark.parametrize("value", ["0", "-3", '"many"', "true", "inf"])
def test_a_bad_spend_value_is_refused(tmp_path: Path, value: str) -> None:
    _write(tmp_path, f"[ops.budgets]\nmax_monthly_cost = {value}\n")
    with pytest.raises(OpsConfigError, match="positive number"):
        load_ops_config(tmp_path)


def test_the_run_limits_stay_whole_numbers(tmp_path: Path) -> None:
    _write(tmp_path, "[ops.budgets]\nmax_concurrency = 1.5\n")
    with pytest.raises(OpsConfigError, match="positive integer"):
        load_ops_config(tmp_path)
