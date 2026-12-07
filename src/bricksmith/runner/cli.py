"""The ``run`` command group: ``plan``, ``apply``, ``gaps``, ``replay`` and ``validate-plan``."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import TYPE_CHECKING

from bricksmith.cli.common import context_from_args, global_parent
from bricksmith.errors import EXIT_OK, EXIT_VALIDATION, UsageError
from bricksmith.runner.service import (
    add_run_options,
    add_selection_options,
    add_sheet_options,
    apply_from_args,
    apply_plans,
    gap_inspector,
    load_sheet_from_args,
    partial_store,
    plans_from_args,
    read_plan,
    selected_plans,
    sheet_plans,
    write_or_emit_plan,
    write_or_emit_plans,
    write_or_emit_sheet,
)

if TYPE_CHECKING:
    import argparse


def _plan(args: argparse.Namespace) -> int:
    if args.sheet:
        write_or_emit_sheet(args, load_sheet_from_args(args), args.out)
        return EXIT_OK
    if args.budget is not None:
        msg = "--budget and --margin judge a load sheet; add --sheet"
        raise UsageError(msg)
    plans, _ = plans_from_args(args)
    write_or_emit_plans(args, plans, args.out)
    return EXIT_VALIDATION if any(plan.errors for plan in plans) else EXIT_OK


def _apply(args: argparse.Namespace) -> int:
    if args.sheet:
        sheet, graph = sheet_plans(args)
        if sheet.verdict != "run":
            sys.stderr.write(f"the load sheet says {sheet.verdict}: {sheet.reason}; plan the load again\n")
            return EXIT_VALIDATION
        return apply_plans(args, sheet.plans, graph, ceiling=sheet.ceiling_seconds)
    plans, graph = selected_plans(args)
    return apply_plans(args, plans, graph)


def _gaps(args: argparse.Namespace) -> int:
    from bricksmith.cli.common import emit  # noqa: PLC0415 - keeps parser construction light
    from bricksmith.graph import load_graph  # noqa: PLC0415
    from bricksmith.params import parse_period_argument  # noqa: PLC0415
    from bricksmith.runner.periods import find_gaps  # noqa: PLC0415

    graph = load_graph(args.project, context=context_from_args(args))
    window = parse_period_argument(args.period)
    gaps = find_gaps(graph, window, gap_inspector(args), args.task)
    ledger = partial_store(args)
    partial = ledger.periods(window, args.task)
    lines = [f"{g.task_id}  {g.period}" for g in gaps] or ["no missing periods"]
    lines += [f"{p.task_id}  {p.period}  partial {p.label()}" for p in partial]
    payload = {
        "gaps": [g.to_dict() for g in gaps],
        "ledger": ledger.source,
        "partial": [p.to_dict() for p in partial],
        "period": args.period,
    }
    emit(args, payload, "\n".join(lines))
    return EXIT_OK


def _replay(args: argparse.Namespace) -> int:
    from bricksmith.graph import load_graph  # noqa: PLC0415 - keeps parser construction light
    from bricksmith.runner.replay import replay_plan  # noqa: PLC0415
    from bricksmith.runner.report import RunReport  # noqa: PLC0415

    graph = load_graph(args.project, context=context_from_args(args))
    with open(args.report_in, encoding="utf-8") as handle:  # noqa: PTH123
        report = RunReport.from_json(handle.read())
    plan = replay_plan(read_plan(args.plan), report, graph)
    if not args.apply:
        write_or_emit_plan(args, plan, args.out)
        return EXIT_VALIDATION if plan.errors else EXIT_OK
    if args.out:
        write_or_emit_plan(args, plan, args.out)
    return apply_from_args(args, plan, graph)


def _validate_plan(args: argparse.Namespace) -> int:
    from bricksmith.cli.common import emit  # noqa: PLC0415 - keeps parser construction light
    from bricksmith.runner.io import default_table_io  # noqa: PLC0415
    from bricksmith.runner.validate import reader_for, validate_plan_schemas  # noqa: PLC0415

    plans, _ = plans_from_args(args)
    if any(plan.errors for plan in plans):
        write_or_emit_plans(args, plans, None)
        return EXIT_VALIDATION
    context = context_from_args(args)
    io = default_table_io(context, project_root=args.project)
    reader = reader_for(io)
    checks = [
        check
        for plan in plans
        for check in validate_plan_schemas(plan, Path(args.project), context, io, reader=reader, timeout=args.timeout)
    ]
    lines: list[str] = []
    for check in checks:
        lines.append(f"{check.state:8} {check.task_id}  {check.reason}".rstrip())
        lines.extend(f"         declared {problem}" for problem in check.declared)
        lines.extend(f"         live {problem}" for problem in check.live)
        if check.error:
            lines.append(f"         {check.error['type']}: {check.error['message']}")
    lines = lines or ["no table task to validate"]
    ok = all(check.ok for check in checks)
    emit(args, {"ok": ok, "tasks": [check.to_dict() for check in checks]}, "\n".join(lines))
    return EXIT_OK if ok else EXIT_VALIDATION


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Register ``run plan``, ``run apply``, ``run gaps``, ``run replay`` and ``run validate-plan``."""
    group = subparsers.add_parser("run", help="plan, apply and replay task runs", parents=[global_parent()])
    commands = group.add_subparsers(dest="command", required=True)

    plan = commands.add_parser(
        "plan", help="select tasks and print the reviewed plan; executes nothing", parents=[global_parent()]
    )
    add_selection_options(plan)
    add_sheet_options(plan)
    plan.add_argument("--out", help="also write the plan JSON (the load sheet JSON with --sheet) to this file")
    plan.set_defaults(handler=_plan)

    apply = commands.add_parser("apply", help="validate and run a plan (or a selection)", parents=[global_parent()])
    add_selection_options(apply)
    add_run_options(apply)
    apply.add_argument("--plan", help="reviewed plan file; without it the selection options build one")
    apply.add_argument(
        "--sheet",
        metavar="FILE",
        help="a load sheet saved by run plan --sheet --out: runs its plans when its verdict is run, starting no task "
        "after its ceiling",
    )
    apply.set_defaults(handler=_apply)

    gaps = commands.add_parser(
        "gaps",
        help="list the periods of a range that hold no rows, and those a segment rerun left partial; writes nothing",
        parents=[global_parent()],
    )
    gaps.add_argument("--project", default=".", help="project root holding bricksmith.toml (default: .)")
    gaps.add_argument("--task", action="append", default=[], help="task id or pattern (default: every period task)")
    gaps.add_argument("--period", required=True, metavar="FIRST..LAST", help="inclusive range of dates to inspect")
    gaps.set_defaults(handler=_gaps)

    replay = commands.add_parser("replay", help="plan the work a run left undone", parents=[global_parent()])
    replay.add_argument("--project", default=".", help="project root holding bricksmith.toml (default: .)")
    replay.add_argument("--plan", required=True, help="the plan the report belongs to")
    replay.add_argument("--report-in", required=True, help="run report JSON from the previous run")
    replay.add_argument("--out", help="write the replay plan JSON to this file")
    replay.add_argument("--apply", action="store_true", help="run the replay plan instead of only printing it")
    add_run_options(replay)
    replay.set_defaults(handler=_replay)

    validate = commands.add_parser(
        "validate-plan",
        help="build each selected table's plan, compare its schema with the declared and live ones; writes nothing",
        parents=[global_parent()],
    )
    add_selection_options(validate)
    validate.add_argument(
        "--timeout",
        type=float,
        default=60.0,
        metavar="SECONDS",
        help="flag a task whose plan takes longer than this to build: it does real work while planning (default: 60)",
    )
    validate.set_defaults(handler=_validate_plan)
