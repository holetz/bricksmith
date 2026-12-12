"""The ``routine`` command group: ``list``, ``plan``, ``run`` and ``status``.

A failed, unknown or overdue routine exits 4 (the validation code); an ``ok`` or ``attention`` run exits 0.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple

from bricksmith.cli.common import context_from_args, emit, global_parent
from bricksmith.errors import EXIT_OK, EXIT_VALIDATION, UsageError, ValidationError
from bricksmith.routines.config import RoutineSpec, load_routines
from bricksmith.routines.ledger import LEDGER_PATH, JsonlLedgerStore
from bricksmith.routines.model import RoutineContext
from bricksmith.routines.run import RunOutcome, routine_status, run_routine

if TYPE_CHECKING:
    import argparse
    from collections.abc import Callable

    from bricksmith.ops.notify import AlertNotifier

ALERTS_PATH = Path(".bricksmith") / "routines" / "alerts.json"


def _log_notifier(args: argparse.Namespace) -> AlertNotifier:
    from bricksmith.ops.adapters import LogAdapter  # noqa: PLC0415 - loaded where used
    from bricksmith.ops.notify import AlertNotifier, JsonFileAlertStore  # noqa: PLC0415

    return AlertNotifier([LogAdapter()], JsonFileAlertStore(Path(args.project) / ALERTS_PATH))


#: Builds the notifier ``routine run --notify`` uses; tests replace it.
notifier_factory: Callable[[argparse.Namespace], AlertNotifier] = _log_notifier


def _now(args: argparse.Namespace) -> datetime:
    if not args.now:
        return datetime.now(UTC)
    try:
        moment = datetime.fromisoformat(args.now)
    except ValueError:
        msg = f"--now must be an ISO 8601 date and time, got {args.now!r}"
        raise ValidationError(msg) from None
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def _named(routines: dict[str, RoutineSpec], name: str) -> RoutineSpec:
    if name not in routines:
        declared = ", ".join(sorted(routines)) or "none"
        msg = f"routine {name!r} is not declared in bricksmith.toml [routines] (declared: {declared})"
        raise ValidationError(msg)
    return routines[name]


def _list(args: argparse.Namespace) -> int:
    routines = load_routines(args.project)
    lines = [
        f"{spec.name:<20} every {spec.every_text:<5} {'enabled ' if spec.enabled else 'disabled'} {spec.implementation}"
        for spec in routines.values()
    ]
    emit(args, {"routines": [s.to_dict() for s in routines.values()]}, "\n".join(lines) or "no routines declared")
    return EXIT_OK


class ApplyEffect(NamedTuple):
    """What a routine does to the workspace when its ``apply`` option is true."""

    writes: str
    destructive: str = ""


#: Routines that act under ``apply = true``, by implementation path (so a ``use`` alias is classified the same way).
APPLY_EFFECTS: dict[str, ApplyEffect] = {
    "bricksmith.evolution.routine:maintenance": ApplyEffect("runs the due table maintenance steps in the workspace"),
    "bricksmith.sandbox.routine:sandbox_sweep": ApplyEffect(
        "drops the expired and untagged sandbox objects from the workspace",
        "drops the expired and untagged sandbox objects",
    ),
    "bricksmith.ops.backup_routine:code_backup": ApplyEffect("writes the code backup archives to the volume"),
}


def _applies(spec: RoutineSpec) -> bool:
    apply = spec.options.get("apply", False)
    if not isinstance(apply, bool):
        msg = f"{spec.name} option apply must be true or false"
        raise ValidationError(msg)
    return apply


def _plan(args: argparse.Namespace) -> int:
    spec = _named(load_routines(args.project), args.name)
    ledger = str(Path(args.project) / LEDGER_PATH)
    effect = APPLY_EFFECTS.get(spec.implementation) if _applies(spec) else None
    writes = [ledger, *([effect.writes] if effect else [])]
    destructive = [effect.destructive] if effect and effect.destructive else []
    payload = {
        "apply": effect is not None,
        "destructive": destructive,
        "ledger": ledger,
        "read_only": effect is None,
        "routine": spec.to_dict(),
        "writes": writes,
    }
    reads = (
        "changes nothing in it"
        if effect is None
        else f"APPLY: {effect.writes}" + (" (destructive)" if destructive else "")
    )
    text = (
        f"routine {spec.name} ({spec.implementation}), every {spec.every_text}\n"
        f"  reads  the project at {args.project} through the routine's own checks; {reads}\n"
        f"  writes one line to {ledger}\n"
        f"  alerts findings at or above {spec.severity} when run with --notify"
    )
    emit(args, payload, text)
    return EXIT_OK


def _selected(args: argparse.Namespace, routines: dict[str, RoutineSpec], store: JsonlLedgerStore) -> list[RoutineSpec]:
    chosen = [bool(args.name), args.all, args.due]
    if sum(chosen) != 1:
        msg = "name exactly one of: a routine name, --all or --due"
        raise UsageError(msg)
    if args.name:
        return [_named(routines, args.name)]
    enabled = [s for s in routines.values() if s.enabled]
    if args.all:
        return enabled
    now = _now(args)
    return [s for s in enabled if routine_status(s, store, now).overdue]


def _run_text(spec: RoutineSpec, outcome: RunOutcome) -> str:
    lines = [f"{spec.name}: {outcome.result.state} - {outcome.result.summary}"]
    lines += [f"  {f.severity:<8} {f.code} {f.subject}: {f.detail}" for f in outcome.result.findings]
    return "\n".join(lines)


def _run(args: argparse.Namespace) -> int:
    routines = load_routines(args.project)
    store = JsonlLedgerStore.for_project(args.project)
    selected = _selected(args, routines, store)
    execution = context_from_args(args) if args.env or args.profile or args.env_file else None
    notifier = notifier_factory(args) if args.notify else None
    root = Path(args.project)
    outcomes = [
        run_routine(spec, RoutineContext(root, execution, spec.options, lambda: _now(args)), store, notifier=notifier)
        for spec in selected
    ]
    text = "\n".join(_run_text(s, o) for s, o in zip(selected, outcomes, strict=True)) or "no routine to run"
    emit(args, {"runs": [o.to_dict() for o in outcomes]}, text)
    return EXIT_OK if all(o.exit_ok for o in outcomes) else EXIT_VALIDATION


def _status(args: argparse.Namespace) -> int:
    routines = load_routines(args.project)
    store = JsonlLedgerStore.for_project(args.project)
    now = _now(args)
    statuses = [routine_status(spec, store, now) for spec in routines.values()]
    lines = [
        f"{s.name:<20} last {s.last_state:<9} {s.last_run or '-':<25} "
        f"{'OVERDUE' if s.overdue and s.enabled else 'ok' if s.enabled else 'disabled'}"
        for s in statuses
    ]
    emit(args, {"routines": [s.to_dict() for s in statuses]}, "\n".join(lines) or "no routines declared")
    overdue = any(s.overdue and s.enabled for s in statuses)
    return EXIT_VALIDATION if args.fail_on_overdue and overdue else EXIT_OK


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Register ``routine list|plan|run|status``."""
    group = subparsers.add_parser(
        "routine", help="declared sustainment routines: list, plan, run and status", parents=[global_parent()]
    )
    commands = group.add_subparsers(dest="command", required=True)

    def command(name: str, help_text: str) -> argparse.ArgumentParser:
        parser = commands.add_parser(name, help=help_text, parents=[global_parent()])
        parser.add_argument("--project", default=".", help="project root holding bricksmith.toml (default: .)")
        return parser

    command("list", "print every declared routine with its cadence and implementation").set_defaults(handler=_list)

    plan = command("plan", "show what a routine reads and writes; nothing runs")
    plan.add_argument("name", help="a declared routine")
    plan.set_defaults(handler=_plan)

    run = command("run", "run one routine, every enabled one (--all) or the overdue ones (--due); appends the ledger")
    run.add_argument("name", nargs="?", help="a declared routine")
    run.add_argument("--all", action="store_true", help="run every enabled routine")
    run.add_argument("--due", action="store_true", help="run the enabled routines that never succeeded or are overdue")
    run.add_argument(
        "--notify", action="store_true", help="send an alert per finding at or above the routine's severity"
    )
    run.add_argument("--now", help="ISO 8601 time the run and overdue checks use (default: now, UTC)")
    run.set_defaults(handler=_run)

    status = command("status", "show each routine's last run and whether it is overdue")
    status.add_argument("--fail-on-overdue", action="store_true", help="exit 4 when an enabled routine is overdue")
    status.add_argument("--now", help="ISO 8601 time overdue is judged against (default: now, UTC)")
    status.set_defaults(handler=_status)
