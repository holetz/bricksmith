"""The ``maintenance`` routine: the declared ``maintenance`` plans of the project's Table tasks that are due.

Each Table task that declares ``maintenance`` is planned with :func:`~bricksmith.evolution.maintenance.plan_maintenance`
(the same plan ``schema maintain`` shows). A table is *due* when its ``schedule`` does not parse as a duration (the
routine's own cadence governs), or when the last run that applied maintenance is older than that duration. Read-only by
default: a due table is a ``maintenance_due`` warning finding and the run is ``attention``. With ``apply = true`` the
steps run through the run's explicit execution context and each table is an info ``maintenance_ran`` finding; a table
whose steps fail is a critical ``maintenance_failed`` finding and the run is ``failed``.

Options (``[routines.maintenance] options``): ``apply`` (default ``false``).
"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any

from bricksmith.errors import BricksmithError, ValidationError
from bricksmith.routines.model import ATTENTION, FAILED, OK, RoutineFinding, RoutineResult
from bricksmith.routines.model import UNKNOWN as UNKNOWN_STATE

if TYPE_CHECKING:
    from datetime import timedelta

    from bricksmith.evolution.maintenance import MaintenancePlan
    from bricksmith.routines.model import RoutineContext

NAME = "maintenance"
DUE = "maintenance_due"
RAN = "maintenance_ran"
FAILURE = "maintenance_failed"
DEFAULT_EVERY = "1d"


def _spark(context: RoutineContext) -> Any:  # noqa: ANN401 - a Spark session (replaced by fakes in tests)
    from bricksmith.clients import Clients  # noqa: PLC0415 - heavy integration, loaded where used

    if context.execution is None:
        msg = "applying maintenance needs an explicit execution context"
        raise ValidationError(msg)
    return Clients(context.execution).spark()


def _cadence(schedule: str | None) -> timedelta | None:
    """Return the duration a ``schedule`` text spells (``"7d"``), or ``None`` for a cron expression or nothing."""
    from bricksmith.routines.config import parse_every  # noqa: PLC0415 - loaded where used

    if not schedule:
        return None
    try:
        return parse_every(schedule, NAME)
    except ValidationError:
        return None


def _last_applied(context: RoutineContext) -> datetime | None:
    from bricksmith.routines.ledger import JsonlLedgerStore  # noqa: PLC0415 - loaded where used
    from bricksmith.routines.run import SUCCESS_STATES  # noqa: PLC0415

    done = [
        e
        for e in JsonlLedgerStore.for_project(context.root).entries(NAME)
        if e.state in SUCCESS_STATES and RAN in e.codes
    ]
    return datetime.fromisoformat(done[-1].finished) if done else None


def _plans(context: RoutineContext) -> list[tuple[str, MaintenancePlan]]:
    from bricksmith.evolution.declaration import task_declaration  # noqa: PLC0415 - loaded where used
    from bricksmith.evolution.errors import SchemaSpecError  # noqa: PLC0415
    from bricksmith.evolution.maintenance import plan_maintenance  # noqa: PLC0415
    from bricksmith.graph.build import load_graph  # noqa: PLC0415

    target = context.execution.bundle_target if context.execution else None
    graph = load_graph(context.root, target=target)
    found: list[tuple[str, MaintenancePlan]] = []
    for node in graph.tasks:
        if not node.metadata.get("maintenance"):
            continue
        try:
            table, declaration = task_declaration(graph, node.id)
        except SchemaSpecError:
            continue
        plan = plan_maintenance(table, declaration.maintenance)
        if plan.steps:
            found.append((node.id, plan))
    return found


def _is_due(plan: MaintenancePlan, last: datetime | None, now: datetime) -> bool:
    cadence = _cadence(plan.schedule)
    return cadence is None or last is None or now - last >= cadence


def maintenance(context: RoutineContext) -> RoutineResult:
    """List the due maintenance of the declared tables; with ``apply`` run it. See the module docstring."""
    apply = context.options.get("apply", False)
    if not isinstance(apply, bool):
        msg = "maintenance option apply must be true or false"
        raise ValidationError(msg)
    try:
        plans = _plans(context)
    except (BricksmithError, OSError, ValueError) as error:
        return RoutineResult(UNKNOWN_STATE, (), (), f"the declared maintenance cannot be read: {error}")
    now = context.clock()
    last = _last_applied(context)
    due = [(task, plan) for task, plan in plans if _is_due(plan, last, now)]
    if not due:
        return RoutineResult(OK, (), (), f"no maintenance due ({len(plans)} table(s) declare it)")
    findings: list[RoutineFinding] = []
    if not apply:
        for task, plan in due:
            detail = f"{plan.target}: {', '.join(plan.operations)} due; run `schema maintain --run` or set apply = true"
            findings.append(RoutineFinding(DUE, "warning", task, detail))
        return RoutineResult(ATTENTION, tuple(findings), (), f"{len(due)} table(s) have maintenance due")
    try:
        spark = _spark(context)
    except (BricksmithError, OSError, ValueError) as error:
        return RoutineResult(UNKNOWN_STATE, (), (), f"maintenance cannot run: {error}")
    from bricksmith.evolution.maintenance import run_maintenance  # noqa: PLC0415 - loaded where used

    for task, plan in due:
        try:
            run_maintenance(spark, plan)
        except Exception as error:  # noqa: BLE001 - a table's failed step is its finding, the others still run
            findings.append(
                RoutineFinding(FAILURE, "critical", task, f"{plan.target}: {type(error).__name__}: {error}")
            )
        else:
            findings.append(RoutineFinding(RAN, "info", task, f"{plan.target}: ran {', '.join(plan.operations)}"))
    failed = sum(1 for f in findings if f.code == FAILURE)
    summary = f"{len(due) - failed} of {len(due)} table(s) maintained"
    return RoutineResult(FAILED if failed else OK, tuple(findings), (), summary)
