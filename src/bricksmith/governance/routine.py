"""The ``governance-drift`` routine: ``governance audit`` as routine findings, never applying anything.

The routine reads the declared governance (``governance.toml``, plus the project's Table tasks) and the live state of
every managed resource through the run's explicit execution context, then turns the audit's findings into routine
findings: the rule is the code, the finding id the subject and ``error`` severity maps to ``critical``. The run is
``failed`` on any critical finding, ``attention`` on any other, ``ok`` with none and ``unknown`` when the declaration
or the workspace cannot be read. The routine has no ``apply``: applying governance stays ``governance apply --confirm``.

Options (``[routines.governance-drift] options``): ``config`` (default ``governance.toml``, relative to the project)
and ``tasks`` (also govern the project's Table tasks, default ``true``) and ``variables`` (a table of strings that fills
the ``{placeholders}`` of resource objects, as ``--var`` does; ``catalog`` defaults to the context's).
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

from bricksmith.errors import BricksmithError, ValidationError
from bricksmith.routines.model import ATTENTION, FAILED, OK, RoutineFinding, RoutineResult
from bricksmith.routines.model import UNKNOWN as UNKNOWN_STATE

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from bricksmith.governance.model import DesiredState, LiveResource
    from bricksmith.routines.model import RoutineContext

_SEVERITY = {"error": "critical", "warning": "warning", "info": "info"}


def _live(context: RoutineContext, desired: DesiredState) -> Mapping[str, LiveResource]:
    """Read the live state of the managed resources; tests replace this to run with no workspace."""
    from bricksmith.clients import Clients  # noqa: PLC0415 - heavy integration, loaded where used
    from bricksmith.governance.adapter import read_live, spark_runner  # noqa: PLC0415

    if context.execution is None:
        msg = "reading the live governance state needs an explicit execution context"
        raise ValidationError(msg)
    return read_live(spark_runner(Clients(context.execution).spark()), desired.resources)


def _options(context: RoutineContext) -> tuple[Path, bool, dict[str, str]]:
    config, tasks = context.options.get("config", "governance.toml"), context.options.get("tasks", True)
    variables = context.options.get("variables", {})
    if not isinstance(config, str) or not isinstance(tasks, bool):
        msg = "governance-drift options: config must be a string and tasks true or false"
        raise ValidationError(msg)
    if not isinstance(variables, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in variables.items()
    ):
        msg = "governance-drift option variables must be a table of strings"
        raise ValidationError(msg)
    return context.root / Path(config), tasks, dict(variables)


def _desired(context: RoutineContext) -> tuple[Any, DesiredState]:
    from bricksmith.governance.config import desired_state, load_config, task_resources, with_task_resources  # noqa: PLC0415

    path, tasks, extra = _options(context)
    config = load_config(path)
    if tasks:
        from bricksmith.graph.build import load_graph  # noqa: PLC0415 - discovery only when tasks are included

        config = with_task_resources(config, task_resources(load_graph(context.root)))
    execution = context.execution
    environment = execution.environment if execution else ""
    catalog = execution.catalog if execution else None
    variables = {**({"catalog": catalog} if catalog else {}), **extra}
    return config, desired_state(config, environment=environment, today=context.clock().date(), variables=variables)


def _findings(items: Sequence[Any]) -> tuple[RoutineFinding, ...]:
    return tuple(
        RoutineFinding(f.rule, _SEVERITY.get(f.severity, "warning"), f.id, f"{f.location}: {f.message}")
        for f in items
        if f.status == "active"
    )


def governance_drift(context: RoutineContext) -> RoutineResult:
    """Audit the declared governance against the live state; see the module docstring for the verdict."""
    from bricksmith.governance.planner import audit_governance  # noqa: PLC0415 - loaded where used
    from bricksmith.governance.report import governance_findings  # noqa: PLC0415

    _options(context)
    if context.execution is None:
        return RoutineResult(UNKNOWN_STATE, (), (), "auditing governance needs an explicit execution context")
    try:
        config, desired = _desired(context)
        report = governance_findings(audit_governance(desired, _live(context, desired)), config.severity)
    except (BricksmithError, OSError, ValueError) as error:
        return RoutineResult(UNKNOWN_STATE, (), (), f"the governance audit cannot run: {error}")
    findings = _findings(report.findings)
    critical = sum(1 for f in findings if f.severity == "critical")
    others = len(findings) - critical
    summary = f"{len(desired.resources)} managed resource(s): {critical} critical, {others} other finding(s)"
    if critical:
        return RoutineResult(FAILED, findings, (), summary)
    return RoutineResult(ATTENTION if findings else OK, findings, (), summary)
