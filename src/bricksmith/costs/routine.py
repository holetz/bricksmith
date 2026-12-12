"""The ``finops`` routine: the six FinOps rules over the project cost table as routine findings.

Options (``[routines.finops] options``): ``rows`` (a ``.csv`` or ``.jsonl`` file of ``usage_daily`` rows) and
``wasted_rows`` (the same for the ``wasted`` kind) read with no workspace, paths relative to the project; or
``warehouse`` with the ``[costs]`` ``table`` (and ``wasted_table``), read through the run's explicit execution
context. A table that cannot be read makes the run ``unknown``; a failed rule makes it ``failed``; a warning, an
unknown rule or the top movers (FO006) make it ``attention``.
"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

from bricksmith.costs.checks import FAIL, INFO, UNKNOWN, WARN, CheckReport, run_checks
from bricksmith.costs.config import load_costs_config
from bricksmith.errors import BricksmithError, ValidationError
from bricksmith.routines.model import ATTENTION, FAILED, OK, RoutineFinding, RoutineResult
from bricksmith.routines.model import UNKNOWN as UNKNOWN_STATE

if TYPE_CHECKING:
    from bricksmith.costs.config import CostsConfig
    from bricksmith.routines.model import RoutineContext

_SEVERITY = {FAIL: "critical", WARN: "warning", UNKNOWN: "warning", INFO: "info"}


def _option(context: RoutineContext, name: str) -> str:
    value = context.options.get(name, "")
    if not isinstance(value, str):
        msg = f"finops option {name} must be a string"
        raise ValidationError(msg)
    return value


def _file_rows(context: RoutineContext, name: str) -> list[dict[str, Any]] | None:
    from bricksmith.monitor.cli import load_rows  # noqa: PLC0415 - loaded where used

    path = _option(context, name)
    return load_rows(str(context.root / Path(path))) if path else None


def _table_rows(
    context: RoutineContext, config: CostsConfig
) -> tuple[list[dict[str, Any]], list[dict[str, Any]] | None]:
    from bricksmith.costs.cli import history_days, read_table  # noqa: PLC0415 - loaded where used

    warehouse = _option(context, "warehouse")
    if not config.table or not warehouse or context.execution is None:
        msg = "reading the cost table needs [costs] table, the warehouse option and an explicit execution context"
        raise ValidationError(msg)
    from bricksmith.clients import Clients  # noqa: PLC0415 - heavy integration, loaded where used
    from bricksmith.monitor.stability.sql import SqlRunner  # noqa: PLC0415

    runner = SqlRunner(Clients(context.execution).workspace(), warehouse, timeout_seconds=300)
    since = context.clock().date() - timedelta(days=history_days(config))
    wasted = read_table(runner, config.wasted_table, since) if config.wasted_table else None
    return read_table(runner, config.table, since), wasted


def _result(report: CheckReport) -> RoutineResult:
    findings = tuple(RoutineFinding(f.code, _SEVERITY[f.status], f.subject, f.detail) for f in report.findings)
    if all(rule.state == UNKNOWN for rule in report.rules):
        return RoutineResult(UNKNOWN_STATE, findings, (), "the cost table has no usage rows to check")
    if report.failed:
        failing = [rule.code for rule in report.rules if rule.state == FAIL]
        return RoutineResult(FAILED, findings, (), f"{len(failing)} rule(s) failed: {', '.join(failing)}")
    if findings:
        return RoutineResult(ATTENTION, findings, (), f"{len(findings)} finding(s), none failing")
    return RoutineResult(OK, (), (), "every FinOps rule passed")


def finops(context: RoutineContext) -> RoutineResult:
    """Return ``failed`` when a rule fails, ``attention`` on warnings or movers and ``unknown`` when unreadable."""
    config = load_costs_config(context.root)
    try:
        if _option(context, "rows"):
            rows, wasted = _file_rows(context, "rows") or [], _file_rows(context, "wasted_rows")
        else:
            rows, wasted = _table_rows(context, config)
    except (BricksmithError, OSError, ValueError, KeyError) as error:
        return RoutineResult(UNKNOWN_STATE, (), (), f"the cost table cannot be read: {error}")
    return _result(run_checks(rows, config, context.clock().date(), wasted))
