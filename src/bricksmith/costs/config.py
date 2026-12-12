"""The ``[costs]`` table of ``bricksmith.toml``: the cost table the FinOps checks read, their thresholds and budgets.

```toml
[costs]
table = "analytics.ops.project_costs"   # the usage_daily cost table the checks read
wasted_table = "analytics.ops.wasted"   # optional: the wasted-runs table, read by the waste rule
unattributed_max_share = 0.10           # FO001
waste_max_share = 0.05                  # FO003
anomaly_k = 4                           # FO002: deviations over the median
baseline_days = 28                      # FO002: the history the bound is built from
recent_days = 3                         # FO002: the last complete days that are judged
min_days = 14                           # FO002: days of history below which the answer is unknown
min_amount = 1.0                        # FO002: a day below this amount is never anomalous
billing_lag_days = 1                    # the newest day is incomplete until this many days have passed
window_days = 30                        # FO001, FO003 and FO005 look at this many days
top = 5                                 # FO006: how many movers are listed

[costs.budgets]
monthly_cost = 350.0                    # the project; [ops.budgets] max_monthly_cost is read when absent
"job:load_orders" = 80.0                # one attribution
```

Every key is optional and has the default shown in :class:`CostsConfig`; an unknown key is refused.
"""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from bricksmith.errors import ConfigError, ValidationError
from bricksmith.tasks.project import PROJECT_FILE

#: The budget key that names the whole project rather than one attribution.
PROJECT_BUDGET = "monthly_cost"
_WHERE = f"{PROJECT_FILE}: [costs]"
_TABLE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*){0,2}$")
_FRACTIONS = ("unattributed_max_share", "waste_max_share")
_COUNTS = ("baseline_days", "recent_days", "min_days", "window_days", "top")
_NUMBERS = ("anomaly_k", "min_amount", "unpriced_max_quantity")
_KEYS = {"table", "wasted_table", "budgets", "billing_lag_days", *_FRACTIONS, *_COUNTS, *_NUMBERS}


@dataclass(frozen=True)
class CostsConfig:
    """The thresholds, windows and budgets of the FinOps checks."""

    table: str = ""
    wasted_table: str = ""
    unattributed_max_share: float = 0.10
    waste_max_share: float = 0.05
    unpriced_max_quantity: float = 0.0
    anomaly_k: float = 4.0
    baseline_days: int = 28
    recent_days: int = 3
    min_days: int = 14
    min_amount: float = 1.0
    billing_lag_days: int = 1
    window_days: int = 30
    top: int = 5
    budgets: dict[str, float] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """Return the serializable form, the values the report prints beside each finding."""
        return {
            "anomaly_k": self.anomaly_k,
            "baseline_days": self.baseline_days,
            "billing_lag_days": self.billing_lag_days,
            "budgets": dict(sorted(self.budgets.items())),
            "min_amount": self.min_amount,
            "min_days": self.min_days,
            "recent_days": self.recent_days,
            "table": self.table,
            "top": self.top,
            "unattributed_max_share": self.unattributed_max_share,
            "unpriced_max_quantity": self.unpriced_max_quantity,
            "waste_max_share": self.waste_max_share,
            "wasted_table": self.wasted_table,
            "window_days": self.window_days,
        }


def _number(value: object, name: str, *, positive: bool = False) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float) or value != value or value == float("inf"):  # noqa: PLR0124 - NaN test
        msg = f"{_WHERE} {name} must be a number"
        raise ValidationError(msg)
    if value < 0 or (positive and value == 0):
        msg = f"{_WHERE} {name} must be {'positive' if positive else 'not negative'}"
        raise ValidationError(msg)
    return float(value)


def _count(value: object, name: str, *, minimum: int = 1) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        msg = f"{_WHERE} {name} must be an integer of at least {minimum}"
        raise ValidationError(msg)
    return value


def _table_name(value: object, name: str) -> str:
    if not isinstance(value, str) or not _TABLE.match(value):
        msg = f"{_WHERE} {name} must be a table name such as catalog.schema.table"
        raise ValidationError(msg)
    return value


def _budgets(value: object) -> dict[str, float]:
    if not isinstance(value, dict):
        msg = f"{_WHERE}.budgets must be a table"
        raise ValidationError(msg)
    found: dict[str, float] = {}
    for key, limit in value.items():
        if not isinstance(key, str) or not key:
            msg = f"{_WHERE}.budgets has an empty key"
            raise ValidationError(msg)
        found[key] = _number(limit, f"budgets.{key}", positive=True)
    return found


def parse_costs_config(  # noqa: C901 - one branch per key kind
    table: dict[str, Any], *, ops_monthly_cost: float | None = None
) -> CostsConfig:
    """Build the configuration from a ``[costs]`` table.

    ``ops_monthly_cost`` (``[ops.budgets] max_monthly_cost``) becomes the project budget when the table declares none.
    """
    unknown = sorted(set(table) - _KEYS)
    if unknown:
        msg = f"{_WHERE}: unknown keys {', '.join(unknown)}; expected {', '.join(sorted(_KEYS))}"
        raise ValidationError(msg)
    values: dict[str, Any] = {}
    for name in ("table", "wasted_table"):
        if name in table:
            values[name] = _table_name(table[name], name)
    for name in _FRACTIONS:
        if name in table:
            share = _number(table[name], name)
            if share > 1:
                msg = f"{_WHERE} {name} is a share between 0 and 1"
                raise ValidationError(msg)
            values[name] = share
    for name in _NUMBERS:
        if name in table:
            values[name] = _number(table[name], name, positive=name == "anomaly_k")
    for name in _COUNTS:
        if name in table:
            values[name] = _count(table[name], name)
    if "billing_lag_days" in table:
        values["billing_lag_days"] = _count(table["billing_lag_days"], "billing_lag_days", minimum=0)
    budgets = _budgets(table["budgets"]) if "budgets" in table else {}
    if PROJECT_BUDGET not in budgets and ops_monthly_cost is not None:
        budgets[PROJECT_BUDGET] = ops_monthly_cost
    return CostsConfig(**values, budgets=budgets)


def load_costs_config(project: Path | str = ".") -> CostsConfig:
    """Return the configuration from ``bricksmith.toml`` under ``project``; a missing file or table is the defaults."""
    from bricksmith.ops.budgets import load_ops_config  # noqa: PLC0415 - loaded where used

    path = Path(project) / PROJECT_FILE
    table: object = {}
    if path.is_file():
        try:
            table = tomllib.loads(path.read_text(encoding="utf-8")).get("costs", {})
        except tomllib.TOMLDecodeError as error:
            msg = f"{path.name} is not valid TOML: {error}"
            raise ConfigError(msg) from None
    if not isinstance(table, dict):
        msg = f"{_WHERE} must be a table"
        raise ValidationError(msg)
    return parse_costs_config(table, ops_monthly_cost=load_ops_config(project).budgets.max_monthly_cost)


__all__ = ["PROJECT_BUDGET", "CostsConfig", "load_costs_config", "parse_costs_config"]
