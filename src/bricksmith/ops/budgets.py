"""Operational budgets from ``bricksmith.toml`` and the dry-run explanation of expensive operations."""

from __future__ import annotations

import json
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from bricksmith.errors import ConfigError
from bricksmith.ops.errors import BudgetExceededError, OpsConfigError
from bricksmith.ops.readiness import InputSpec
from bricksmith.plan.model import RUN

if TYPE_CHECKING:
    from collections.abc import Mapping

    from bricksmith.plan.model import Plan

PROJECT_FILE = "bricksmith.toml"
MAINTENANCE_OPERATIONS = frozenset({"cluster", "optimize", "vacuum"})
_REWRITES = frozenset({"overwrite", "static_refresh", "replace_partitions"})
_MERGES = frozenset({"merge", "scd2"})
_INT_KEYS = ("max_concurrency", "max_transfer_bytes", "max_scan_bytes", "max_maintenance_ops")
#: Monthly spend limits the portal's Costs screen compares with the billing system tables (not enforced by a run).
_SPEND_KEYS = ("max_monthly_dbus", "max_monthly_cost")
#: The per-run cost ceiling and the alert factor over a declared estimate (checked by ``ops.run_cost``).
_RUN_COST_KEYS = ("max_run_cost", "run_cost_alert_factor")
DEFAULT_RUN_COST_FACTOR = 1.5
_BUDGET_KEYS = (*_INT_KEYS, *_SPEND_KEYS, *_RUN_COST_KEYS)


@dataclass(frozen=True)
class Budgets:
    """Limits for one run; ``None`` means no limit declared."""

    max_concurrency: int | None = None
    max_transfer_bytes: int | None = None
    max_scan_bytes: int | None = None
    max_maintenance_ops: int | None = None
    #: Monthly DBU limit; read by the portal's Costs screen against ``system.billing.usage``.
    max_monthly_dbus: float | None = None
    #: Monthly money limit in the list-price currency of the billing tables; read by the Costs screen.
    max_monthly_cost: float | None = None
    #: Ceiling for the measured cost of one run, in the list-price currency; ``ops`` alerts above it.
    max_run_cost: float | None = None
    #: Alert when the measured run cost exceeds the declared estimate by this factor (greater than 1).
    run_cost_alert_factor: float = DEFAULT_RUN_COST_FACTOR


@dataclass(frozen=True)
class TaskEstimate:
    """Sizes a project *declares* for a task (never measured or guessed by bricksmith)."""

    transfer_bytes: int | None = None
    scan_bytes: int | None = None


@dataclass(frozen=True)
class OpsConfig:
    """The ``[ops]`` tables of ``bricksmith.toml``."""

    budgets: Budgets = field(default_factory=Budgets)
    estimates: Mapping[str, TaskEstimate] = field(default_factory=dict)
    inputs: tuple[InputSpec, ...] = ()


def _positive(value: object, where: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < 1:
        msg = f"{PROJECT_FILE}: {where} must be a positive integer"
        raise OpsConfigError(msg)
    return value


def _amount(value: object, where: str) -> float:
    if not isinstance(value, int | float) or isinstance(value, bool) or not value > 0 or value == float("inf"):
        msg = f"{PROJECT_FILE}: {where} must be a positive number"
        raise OpsConfigError(msg)
    return float(value)


def _estimate(data: Mapping[str, Any], where: str) -> TaskEstimate:
    return TaskEstimate(
        _positive(data["transfer_bytes"], where) if "transfer_bytes" in data else None,
        _positive(data["scan_bytes"], where) if "scan_bytes" in data else None,
    )


def parse_ops_config(data: Mapping[str, Any]) -> OpsConfig:
    """Validate the ``ops`` table of a parsed project file."""
    ops = data.get("ops", {})
    if not isinstance(ops, dict):
        msg = f"{PROJECT_FILE}: [ops] must be a table"
        raise OpsConfigError(msg)
    raw = ops.get("budgets", {})
    unknown = sorted(set(raw) - set(_BUDGET_KEYS)) if isinstance(raw, dict) else []
    if not isinstance(raw, dict) or unknown:
        msg = f"{PROJECT_FILE}: [ops.budgets] accepts only {list(_BUDGET_KEYS)}" + (
            f"; got {unknown}" if unknown else ""
        )
        raise OpsConfigError(msg)
    ints = {k: _positive(v, f"ops.budgets.{k}") for k, v in raw.items() if k in _INT_KEYS}
    spend = {k: _amount(v, f"ops.budgets.{k}") for k, v in raw.items() if k in _SPEND_KEYS}
    run_cost = {k: _amount(v, f"ops.budgets.{k}") for k, v in raw.items() if k in _RUN_COST_KEYS}
    factor = run_cost.get("run_cost_alert_factor", DEFAULT_RUN_COST_FACTOR)
    if factor <= 1:
        msg = f"{PROJECT_FILE}: ops.budgets.run_cost_alert_factor must be greater than 1"
        raise OpsConfigError(msg)
    budgets = Budgets(
        ints.get("max_concurrency"), ints.get("max_transfer_bytes"), ints.get("max_scan_bytes"),
        ints.get("max_maintenance_ops"), spend.get("max_monthly_dbus"), spend.get("max_monthly_cost"),
        run_cost.get("max_run_cost"), factor,
    )  # fmt: skip
    estimates = {str(task): _estimate(v, f"ops.estimates.{task}") for task, v in dict(ops.get("estimates", {})).items()}
    return OpsConfig(budgets, estimates, _inputs(ops.get("inputs", [])))


def _inputs(rows: object) -> tuple[InputSpec, ...]:
    """Build the ``[[ops.inputs]]`` specs; a wrong one is told by its place and never by its values."""
    if not isinstance(rows, list):
        msg = f"{PROJECT_FILE}: [[ops.inputs]] must be an array of tables"
        raise OpsConfigError(msg)
    found: list[InputSpec] = []
    for number, row in enumerate(rows, 1):
        try:
            found.append(InputSpec.from_dict(row))
        except (KeyError, TypeError, ValueError) as error:
            why = "needs table" if isinstance(error, KeyError) else "has a value of the wrong type"
            msg = f"{PROJECT_FILE}: invalid [[ops.inputs]] entry #{number}: it {why} ({type(error).__name__})"
            raise OpsConfigError(msg) from None
    return tuple(found)


def load_ops_config(root: Path | str = ".") -> OpsConfig:
    """Read the ``[ops]`` tables under ``root``; a missing file yields no budgets."""
    path = Path(root) / PROJECT_FILE
    if not path.is_file():
        return OpsConfig()
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as error:
        msg = f"{PROJECT_FILE} is not valid TOML: {error}"
        raise ConfigError(msg) from None
    return parse_ops_config(data)


@dataclass(frozen=True)
class ExpensiveOperation:
    """One operation of the plan that costs more than a plain append."""

    task_id: str
    target: str
    operation: str
    reason: str

    def to_dict(self) -> dict[str, str]:
        """Return the serializable form."""
        return {"operation": self.operation, "reason": self.reason, "target": self.target, "task_id": self.task_id}


@dataclass(frozen=True)
class BudgetViolation:
    """A declared budget the plan would exceed."""

    budget: str
    limit: int
    observed: int
    message: str

    def to_dict(self) -> dict[str, object]:
        """Return the serializable form."""
        return {"budget": self.budget, "limit": self.limit, "message": self.message, "observed": self.observed}


@dataclass(frozen=True)
class DryRunExplanation:
    """What a plan would cost, which budgets it breaks and which tasks could not be checked."""

    concurrency: int
    expensive: tuple[ExpensiveOperation, ...]
    violations: tuple[BudgetViolation, ...]
    totals: Mapping[str, int]
    unchecked: tuple[str, ...]

    @property
    def ok(self) -> bool:
        """Tell whether no declared budget is violated."""
        return not self.violations

    def to_dict(self) -> dict[str, object]:
        """Return the serializable form."""
        return {
            "concurrency": self.concurrency,
            "expensive": [e.to_dict() for e in self.expensive],
            "ok": self.ok,
            "totals": dict(self.totals),
            "unchecked": list(self.unchecked),
            "violations": [v.to_dict() for v in self.violations],
        }

    def to_text(self) -> str:
        """Return a human explanation."""
        lines = [
            f"concurrency {self.concurrency}; declared totals: " + ", ".join(f"{k}={v}" for k, v in self.totals.items())
        ]
        lines.extend(f"expensive: {e.task_id} -> {e.target} ({e.operation}): {e.reason}" for e in self.expensive)
        lines.extend(f"VIOLATION {v.budget}: {v.message}" for v in self.violations)
        if self.unchecked:
            lines.append("no declared size for: " + ", ".join(self.unchecked) + " (budget cannot be verified for them)")
        lines.append("budgets respected" if self.ok else "budgets VIOLATED; the run should not start")
        return "\n".join(lines)

    def enforce(self) -> None:
        """Raise :class:`BudgetExceededError` listing every violation."""
        if self.violations:
            raise BudgetExceededError("; ".join(v.message for v in self.violations))


def _entry_estimate(task_id: str, ops: Mapping[str, Any], declared: Mapping[str, TaskEstimate]) -> TaskEstimate:
    found = declared.get(task_id)
    if found:
        return found
    return _estimate(ops, f"ops in {task_id}")


def explain_plan(plan: Plan, config: OpsConfig, *, concurrency: int) -> DryRunExplanation:
    """Explain the expensive operations of ``plan`` and check ``config.budgets`` before anything runs.

    Transfer and scan sizes come only from declarations (``[ops.estimates."<task id>"]`` or a task's
    ``ops`` attribute); a task with writes, sinks or maintenance and no declared size is listed
    under ``unchecked`` rather than assumed to be small.
    """
    budgets = config.budgets
    expensive: list[ExpensiveOperation] = []
    transfer = scan = maintenance = 0
    unchecked: list[str] = []
    for entry in (e for e in plan.entries if e.action == RUN):
        estimate = _entry_estimate(entry.task_id, entry.ops, config.estimates)
        transfer += estimate.transfer_bytes or 0
        scan += estimate.scan_bytes or 0
        heavy = bool(entry.sinks)
        for target in entry.targets:
            for op in target.operations:
                if op in MAINTENANCE_OPERATIONS:
                    maintenance += 1
                    expensive.append(ExpensiveOperation(entry.task_id, target.physical, op, "maintenance operation"))
                elif op in _REWRITES:
                    heavy = True
                    expensive.append(
                        ExpensiveOperation(entry.task_id, target.physical, op, "rewrites the target table")
                    )
                elif op in _MERGES:
                    heavy = True
                    expensive.append(
                        ExpensiveOperation(entry.task_id, target.physical, op, "scans the target to match keys")
                    )
        expensive.extend(
            ExpensiveOperation(entry.task_id, sink, "external_sink", "transfers data outside the workspace tables")
            for sink in entry.sinks
        )
        needs = (budgets.max_transfer_bytes is not None and entry.sinks) or (
            budgets.max_scan_bytes is not None and heavy
        )
        if needs and estimate == TaskEstimate():
            unchecked.append(entry.task_id)
    violations = _violations(budgets, concurrency, transfer, scan, maintenance)
    totals = {"maintenance_ops": maintenance, "scan_bytes": scan, "transfer_bytes": transfer}
    return DryRunExplanation(concurrency, tuple(expensive), violations, totals, tuple(unchecked))


def _violations(
    budgets: Budgets, concurrency: int, transfer: int, scan: int, maintenance: int
) -> tuple[BudgetViolation, ...]:
    pairs = (
        ("max_concurrency", budgets.max_concurrency, concurrency, "requested concurrency"),
        ("max_transfer_bytes", budgets.max_transfer_bytes, transfer, "declared transfer bytes"),
        ("max_scan_bytes", budgets.max_scan_bytes, scan, "declared scan bytes"),
        ("max_maintenance_ops", budgets.max_maintenance_ops, maintenance, "maintenance operations"),
    )
    return tuple(
        BudgetViolation(name, limit, observed, f"{label} {observed} exceeds {name} = {limit}")
        for name, limit, observed, label in pairs
        if limit is not None and observed > limit
    )


def to_json(explanation: DryRunExplanation) -> str:
    """Return sorted JSON for an explanation."""
    return json.dumps(explanation.to_dict(), indent=2, sort_keys=True) + "\n"
