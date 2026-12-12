"""The ``genie`` routine: every declared Genie agent's quality, cost, doctor and feedback checks in one pass.

The usage tables the project already collects (``messages``, ``benchmarks``, ``feedback`` and ``agent_cost`` of
:class:`~bricksmith.tasks.GenieUsageTable`) are read once through the run's explicit execution context; then, for each
agent of ``[bundle] genie_spaces``, the routine runs the quality and drift measures (:mod:`bricksmith.monitor.genie`),
the budget measures (:mod:`bricksmith.monitor.genie_cost`, budgets from ``[genie.budgets]``), the doctor
(:mod:`bricksmith.dab.genie_doctor`, GD001-GD006) and the age of the thumbs-down nobody triaged.

Every failed check or fired alert is one finding whose subject is the agent key and whose code is the doctor's code or
the alert's kind; a check that answers ``unknown`` is a ``warning`` finding, so a missing table or grant is visible. The
run is ``failed`` on any ``critical`` finding, ``attention`` on any other, ``ok`` with none and ``unknown`` when the
tables cannot be read at all. Options (``[routines.genie] options``): ``warehouse`` (the SQL warehouse the tables are
read on; default the first agent's own), ``window_days`` (default 7), ``max_feedback_days`` (default 14) and ``agents``
(a subset of the declared keys).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING, Any

from bricksmith.errors import BricksmithError, ValidationError
from bricksmith.routines.model import ATTENTION, FAILED, OK, SEVERITIES, RoutineFinding, RoutineResult
from bricksmith.routines.model import UNKNOWN as UNKNOWN_STATE

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from datetime import datetime
    from pathlib import Path

    from bricksmith.dab.genie_doctor import Check, Workspace
    from bricksmith.dab.genie_rows import UsageTables
    from bricksmith.dab.model import GenieSpaceResource
    from bricksmith.monitor.genie_cost import GenieBudget
    from bricksmith.monitor.stability.sql import SqlRunner
    from bricksmith.ops.notify import AlertEvent
    from bricksmith.routines.model import RoutineContext

#: How many days of messages and feedback are read, at least; the backlog and the month's costs live in them.
LOOKBACK_DAYS = 90
DEFAULT_WINDOW_DAYS = 7.0
DEFAULT_MAX_FEEDBACK_DAYS = 14.0


@dataclass(frozen=True)
class _Options:
    warehouse: str
    window_days: float
    max_feedback_days: float
    agents: tuple[str, ...]


@dataclass(frozen=True)
class _Rows:
    """The usage rows of the whole project, each kind read once; ``None`` is a kind that could not be read."""

    messages: Sequence[Mapping[str, Any]] | None
    benchmarks: Sequence[Mapping[str, Any]] | None
    feedback: Sequence[Mapping[str, Any]] | None
    agent_cost: Sequence[Mapping[str, Any]] | None


def _number(options: Mapping[str, Any], name: str, default: float) -> float:
    value = options.get(name, default)
    if isinstance(value, bool) or not isinstance(value, int | float) or value <= 0:
        msg = f"genie option {name} must be a positive number, got {value!r}"
        raise ValidationError(msg)
    return float(value)


def _options(context: RoutineContext) -> _Options:
    options = context.options
    warehouse = options.get("warehouse", "")
    agents = options.get("agents", ())
    if not isinstance(warehouse, str):
        msg = "genie option warehouse must be a string"
        raise ValidationError(msg)
    if isinstance(agents, str) or not all(isinstance(item, str) for item in agents):
        msg = "genie option agents must be a list of declared agent keys"
        raise ValidationError(msg)
    return _Options(
        warehouse,
        _number(options, "window_days", DEFAULT_WINDOW_DAYS),
        _number(options, "max_feedback_days", DEFAULT_MAX_FEEDBACK_DAYS),
        tuple(agents),
    )


def _severity(value: str) -> str:
    return value if value in SEVERITIES else "warning"


def _read(
    runner: SqlRunner, tables: UsageTables, now: datetime, window_days: float
) -> tuple[_Rows, list[RoutineFinding]]:
    """Read each declared kind once; an unreadable or undeclared kind is ``None`` and a warning finding."""
    from bricksmith.dab import genie_rows  # noqa: PLC0415 - loaded where used

    month = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    recent = now - timedelta(days=max(window_days, LOOKBACK_DAYS))
    starts = {
        "messages": recent,
        "feedback": recent,
        "benchmarks": genie_rows.benchmark_since(now),
        "agent_cost": month,
    }
    findings: list[RoutineFinding] = []
    missing = tables.missing()
    if missing:
        detail = (
            f"no Genie usage table of kind {', '.join(missing)} is declared, so the checks that read it are unknown"
        )
        findings.append(RoutineFinding("genie_tables", "warning", "project", detail))
    found: dict[str, list[dict[str, Any]] | None] = {}
    for kind, start in starts.items():
        if kind in missing:
            found[kind] = None
            continue
        try:
            found[kind] = genie_rows.load(runner, tables, kind, since=start)
        except (BricksmithError, OSError, ValueError) as error:
            found[kind] = None
            findings.append(RoutineFinding("genie_rows", "warning", kind, f"the {kind} table cannot be read: {error}"))
    return _Rows(found["messages"], found["benchmarks"], found["feedback"], found["agent_cost"]), findings


def _mine(
    rows: Sequence[Mapping[str, Any]] | None, ids: Sequence[str], key: str = ""
) -> list[Mapping[str, Any]] | None:
    if rows is None:
        return None
    return [
        row for row in rows if str(row.get("space_id") or "") in ids or (key and str(row.get("space") or "") == key)
    ]


def _alert(key: str, alert: AlertEvent) -> RoutineFinding:
    return RoutineFinding(alert.kind, _severity(alert.severity), key, alert.message)


def _check(key: str, check: Check) -> RoutineFinding | None:
    if check.status.value == "ok":
        return None
    severity = "critical" if check.status.value == "failed" else "warning"
    return RoutineFinding(check.code, severity, key, check.detail)


def _feedback(key: str, ids: Sequence[str], rows: _Rows, options: _Options, now: datetime) -> list[RoutineFinding]:
    if rows.messages is None or rows.feedback is None:
        return []
    from bricksmith.dab.genie_feedback import thumbs_down_backlog  # noqa: PLC0415 - loaded where used

    backlog = thumbs_down_backlog(rows.messages, rows.feedback, now=now, max_age_days=options.max_feedback_days)
    found = []
    for item in backlog:
        if item.space_id in ids and item.over_limit > 0:
            detail = (
                f"{item.open} thumbs-down not triaged, the oldest {item.oldest_days} day(s) old; "
                f"{item.over_limit} older than {options.max_feedback_days:g} day(s)"
            )
            found.append(RoutineFinding("genie_feedback", "critical", key, detail))
    return found


def _agent(  # noqa: PLR0913 - the resource, the shared ports, the rows, the budgets, the options and the clock
    resource: GenieSpaceResource,
    *,
    ports: tuple[Workspace, Any],
    rows: _Rows,
    declared: Sequence[GenieBudget],
    options: _Options,
    root: Path,
    now: datetime,
) -> list[RoutineFinding]:
    from bricksmith.dab import genie_doctor as doctor  # noqa: PLC0415 - loaded where used
    from bricksmith.dab.genie_rows import budgets_for  # noqa: PLC0415
    from bricksmith.monitor.genie import monitor_genie  # noqa: PLC0415
    from bricksmith.monitor.genie_cost import monitor_genie_cost  # noqa: PLC0415

    workspace, grants = ports
    key = resource.key
    try:
        ids = [space.id for space in workspace.spaces() if space.title == resource.title]
    except Exception:  # noqa: BLE001 - an unreadable listing is GD001's finding, never a crash of the routine
        ids = []
    messages, cost = _mine(rows.messages, ids), _mine(rows.agent_cost, ids)
    benchmarks = _mine(rows.benchmarks, ids, key)
    budgets = budgets_for(declared, key, ids)
    findings: list[RoutineFinding] = []
    if messages is not None or benchmarks is not None:
        report = monitor_genie(
            messages or (), benchmarks or (), window_start=now - timedelta(days=options.window_days), window_end=now
        )
        findings += [_alert(key, alert) for alert in report.alerts]
    if cost is not None and budgets:
        spend = monitor_genie_cost(cost, messages or (), budgets, month=now.strftime("%Y-%m"))
        findings += [_alert(key, alert) for alert in spend.alerts]
    inputs = doctor.Inputs(
        grants=grants, history=root / ".bricksmith" / "genie" / key, messages=messages, cost=cost, budgets=budgets
    )
    limits = doctor.Thresholds(window_days=options.window_days)
    checks = doctor.diagnose(
        resource, workspace, inputs, space_id=ids[0] if len(ids) == 1 else None, limits=limits, now=now
    )
    findings += [item for item in (_check(key, check) for check in checks) if item is not None]
    return findings + _feedback(key, ids, rows, options, now)


def _declared(context: RoutineContext, options: _Options) -> tuple[GenieSpaceResource, ...] | RoutineResult:
    from bricksmith.dab.build import build_resources  # noqa: PLC0415 - loaded where used

    target = context.execution.bundle_target if context.execution else None
    assembly = build_resources(context.root, target=target)
    if not assembly.ok:
        return RoutineResult(
            UNKNOWN_STATE, (), (), "the project's Genie agents cannot be assembled: fix the diagnostics"
        )
    spaces = assembly.resources.genie_spaces
    unknown = sorted(set(options.agents) - {space.key for space in spaces})
    if unknown:
        known = ", ".join(space.key for space in spaces) or "none"
        msg = f"genie option agents names {', '.join(unknown)}, which is not declared (declared: {known})"
        raise ValidationError(msg)
    return tuple(space for space in spaces if not options.agents or space.key in options.agents)


def _verdict(findings: Sequence[RoutineFinding], agents: int, missing: Sequence[str]) -> RoutineResult:
    critical = sum(1 for item in findings if item.severity == "critical")
    note = f"; no usage table of kind {', '.join(missing)}" if missing else ""
    summary = f"{agents} Genie agent(s) checked: {critical} critical, {len(findings) - critical} other finding(s){note}"
    if critical:
        return RoutineResult(FAILED, tuple(findings), (), summary)
    return RoutineResult(ATTENTION if findings else OK, tuple(findings), (), summary)


def run(context: RoutineContext) -> RoutineResult:
    """Check every declared Genie agent from the usage tables; see the module docstring for the verdict."""
    options = _options(context)
    declared = _declared(context, options)
    if isinstance(declared, RoutineResult):
        return declared
    if not declared:
        return RoutineResult(OK, (), (), "no Genie agent declared")
    warehouse = options.warehouse or next((s.warehouse_id for s in declared if "${" not in s.warehouse_id), "")
    if context.execution is None or not warehouse:
        reason = "an explicit execution context and the warehouse option (or an agent with a plain warehouse id)"
        return RoutineResult(UNKNOWN_STATE, (), (), f"reading the usage tables needs {reason}")
    from bricksmith.dab import genie_doctor as doctor  # noqa: PLC0415 - loaded where used
    from bricksmith.dab import genie_rows  # noqa: PLC0415
    from bricksmith.monitor import cli as monitor_cli  # noqa: PLC0415
    from bricksmith.monitor.genie_cost import load_budgets  # noqa: PLC0415

    now = context.clock()
    try:
        tables = genie_rows.resolve(context.root, target=context.execution.bundle_target, context=context.execution)
        budgets = load_budgets(context.root)
        rows, findings = _read(monitor_cli.genie_runner(context.execution, warehouse), tables, now, options.window_days)
        ports = doctor.connect(context.execution)
    except (BricksmithError, OSError, ValueError) as error:
        return RoutineResult(UNKNOWN_STATE, (), (), f"the Genie usage tables cannot be read: {error}")
    for resource in declared:
        findings += _agent(
            resource, ports=ports, rows=rows, declared=budgets, options=options, root=context.root, now=now
        )
    return _verdict(findings, len(declared), tables.missing())


__all__ = ["run"]
