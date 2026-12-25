"""The ``stability`` routine: the stored stability status of every dataset as routine findings.

It reads what ``stability status`` reads (the dataset view of the stability tables) and never writes. A dataset whose
last run failed its gate is a critical ``stability_gate_failed`` finding, a run that errored a critical
``stability_run_error``, a red latest period a warning ``stability_red`` and a yellow one an info ``stability_yellow``.
The run is ``failed`` on any critical finding, ``attention`` on any other, ``ok`` with none and ``unknown`` when the
tables cannot be read or hold no dataset.

Options (``[routines.stability] options``): ``warehouse`` and ``scope`` (``catalog.schema`` of the stability tables),
both required, and ``prefix`` (default ``stability_``). The tables are read through the run's explicit context.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from bricksmith.errors import BricksmithError, ValidationError
from bricksmith.monitor.operations import failure_of
from bricksmith.routines.model import ATTENTION, FAILED, OK, RoutineFinding, RoutineResult
from bricksmith.routines.model import UNKNOWN as UNKNOWN_STATE

if TYPE_CHECKING:
    from collections.abc import Mapping

    from bricksmith.routines.model import RoutineContext

GATE_FAILED = "stability_gate_failed"
RUN_ERROR = "stability_run_error"
RED = "stability_red"
YELLOW = "stability_yellow"


def _option(options: Mapping[str, Any], name: str, default: str = "") -> str:
    value = options.get(name, default)
    if not isinstance(value, str):
        msg = f"stability option {name} must be a string"
        raise ValidationError(msg)
    return value


def _status_rows(context: RoutineContext, warehouse: str, scope: str, prefix: str) -> list[dict[str, Any]]:
    """Read the dataset status rows; tests replace this to run with no workspace."""
    from bricksmith.clients import Clients  # noqa: PLC0415 - heavy integration, loaded where used
    from bricksmith.monitor.stability.ops import Operations  # noqa: PLC0415
    from bricksmith.monitor.stability.sql import SqlRunner  # noqa: PLC0415

    if context.execution is None:
        msg = "reading the stability tables needs an explicit execution context"
        raise ValidationError(msg)
    workspace = Clients(context.execution).workspace()
    return Operations(SqlRunner(workspace, warehouse), scope, prefix=prefix).status()


def _findings(rows: list[dict[str, Any]]) -> list[RoutineFinding]:
    found: list[RoutineFinding] = []
    for row in rows:
        dataset = str(row.get("dataset", ""))
        run, status, period = (
            str(row.get("last_run_status") or ""),
            str(row.get("status") or ""),
            row.get("latest_period"),
        )
        if run == "failed":
            found.append(
                RoutineFinding(GATE_FAILED, "critical", dataset, f"the last run failed its gate (period {period})")
            )
        elif run == "error":
            found.append(RoutineFinding(RUN_ERROR, "critical", dataset, "the last stability run errored"))
        elif status == "red":
            found.append(RoutineFinding(RED, "warning", dataset, f"the latest period {period} is red"))
        elif status == "yellow":
            found.append(RoutineFinding(YELLOW, "info", dataset, f"the latest period {period} is yellow"))
    return found


def stability(context: RoutineContext) -> RoutineResult:
    """Report each dataset's stored stability status; see the module docstring for the verdict."""
    warehouse, scope = _option(context.options, "warehouse"), _option(context.options, "scope")
    prefix = _option(context.options, "prefix", "stability_")
    if not warehouse or not scope:
        return RoutineResult(UNKNOWN_STATE, (), (), "stability needs the warehouse and scope options")
    try:
        rows = _status_rows(context, warehouse, scope, prefix)
    except (BricksmithError, OSError, ValueError) as error:
        return RoutineResult(UNKNOWN_STATE, (), (), f"the stability tables cannot be read: {failure_of(error)}")
    if not rows:
        return RoutineResult(UNKNOWN_STATE, (), (), "the stability tables hold no dataset")
    findings = _findings(rows)
    critical = sum(1 for f in findings if f.severity == "critical")
    summary = f"{len(rows)} dataset(s) checked: {critical} critical, {len(findings) - critical} other finding(s)"
    if critical:
        return RoutineResult(FAILED, tuple(findings), (), summary)
    return RoutineResult(ATTENTION if findings else OK, tuple(findings), (), summary)
