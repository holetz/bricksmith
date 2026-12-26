"""The ``run`` command group: plan, apply, submit, gaps, replay, stale, simulate, startup, validate-plan, preflight."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import TYPE_CHECKING

from bricksmith.cli.common import context_from_args, global_parent
from bricksmith.errors import EXIT_OK, EXIT_VALIDATION, UsageError
from bricksmith.runner.project_ref import project_root
from bricksmith.runner.service import (
    add_run_options,
    add_selection_options,
    add_sheet_options,
    apply_from_args,
    apply_plans,
    check_sheet_staging,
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
    from collections.abc import Callable

    from bricksmith.context import ExecutionContext
    from bricksmith.plan.model import Plan
    from bricksmith.runner.fingerprint import FingerprintSource
    from bricksmith.runner.launcher import LauncherSettings
    from bricksmith.runner.proof import LadderResult
    from bricksmith.runner.queue_preflight import ConnectionAccess
    from bricksmith.runner.simulate import Observation, SimulationResult
    from bricksmith.runner.submit import SubmitRequest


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


def _ladder(args: argparse.Namespace) -> LadderResult | None:
    """Check the proof ladder of a real run before it starts; ``None`` for a free run."""
    from bricksmith.runner.proof import check_ladder  # noqa: PLC0415 - keeps parser construction light
    from bricksmith.slicing import with_slice  # noqa: PLC0415

    context = with_slice(context_from_args(args), args.project, getattr(args, "slice", None))
    chosen = context.slice
    return check_ladder(
        args.project, context, sliced=chosen is not None and not chosen.everything, waive=args.waive_proof
    )


def _prove(args: argparse.Namespace, code: int) -> int:
    """Record the rung a finished ``run apply`` earned: a dry run proves the plan, a sliced real run the slice."""
    from bricksmith.runner.proof import PLAN, SLICE, record_proof  # noqa: PLC0415 - keeps parser construction light
    from bricksmith.slicing import with_slice  # noqa: PLC0415

    if code != EXIT_OK:
        return code
    context = with_slice(context_from_args(args), args.project, getattr(args, "slice", None))
    if args.dry_run:
        record_proof(args.project, PLAN, target=context.bundle_target)
    elif context.slice is not None and not context.slice.everything:
        record_proof(args.project, SLICE, target=context.bundle_target)
    return code


def _apply(args: argparse.Namespace) -> int:
    proof = None if args.dry_run else _ladder(args)
    if args.sheet:
        sheet, graph = sheet_plans(args)
        if sheet.verdict != "run":
            sys.stderr.write(f"the load sheet says {sheet.verdict}: {sheet.reason}; plan the load again\n")
            return EXIT_VALIDATION
        return _prove(args, apply_plans(args, sheet.plans, graph, ceiling=sheet.ceiling_seconds, proof=proof))
    plans, graph = selected_plans(args)
    return _prove(args, apply_plans(args, plans, graph, proof=proof))


def _submit_lines(request: SubmitRequest, *, applied: int | None) -> str:
    def seconds(value: float | None) -> str:
        return "-" if value is None else f"{value:.0f} s"

    lines = [
        f"run      {request.run_name}",
        f"compute  {request.compute}",
        f"tasks    {', '.join(request.tasks) or '-'}",
        f"estimate {seconds(request.estimate_seconds)}  ceiling {seconds(request.ceiling_seconds)} (the run's timeout)",
    ]
    cost = request.cost
    if cost is None:
        lines.append("cost     not priced (give --rate)")
    else:
        most = f" (at most {cost[1]:.2f})" if cost[1] is not None else ""
        lines.append(f"cost     ~{cost[0]:.2f}{most} at {request.rate:g} per hour")
    lines.append(f"sheet    {request.sheet_path}")
    lines.extend(f"refused  {problem}" for problem in request.problems())
    if applied is None:
        lines.append("preview  nothing submitted; add --apply to upload the sheet and submit the run")
    else:
        lines.append(f"submitted run {applied}")
    return "\n".join(lines)


def _submit(args: argparse.Namespace) -> int:
    from bricksmith.cli.common import emit  # noqa: PLC0415 - keeps parser construction light
    from bricksmith.dab.spec import load_settings  # noqa: PLC0415
    from bricksmith.runner import submit as launcher  # noqa: PLC0415
    from bricksmith.runner.load import LoadSheet  # noqa: PLC0415

    context = context_from_args(args)
    if not context.bundle_target:
        msg = "run submit needs the bundle target the project was deployed to: pass --target"
        raise UsageError(msg)
    sheet = LoadSheet.from_json(Path(args.sheet).read_text(encoding="utf-8"))
    check_sheet_staging(sheet, args.project)
    request = launcher.prepare_submit(
        sheet,
        load_settings(args.project),
        target=context.bundle_target,
        compute=args.compute,
        root=args.root,
        wheel=args.wheel,
        env=args.env,
        rate=args.rate,
    )
    applied = None
    proof = None
    if args.apply:
        from bricksmith.runner.proof import check_ladder  # noqa: PLC0415

        proof = check_ladder(args.project, context, waive=args.waive_proof)
        submitter = launcher.sdk_submitter(context)
        applied = launcher.submit(request, sheet, project_root=args.project, context=context, submitter=submitter)
    lines = _submit_lines(request, applied=applied)
    if proof is not None:
        lines += f"\n{proof.line()}"
    payload = {**request.to_dict(), "run_id": applied}
    emit(args, {**payload, "proof": proof.to_dict()} if proof is not None else payload, lines)
    return EXIT_VALIDATION if applied is None and request.problems() else EXIT_OK


def _gaps(args: argparse.Namespace) -> int:
    from bricksmith.cli.common import emit  # noqa: PLC0415 - keeps parser construction light
    from bricksmith.graph.build import load_graph  # noqa: PLC0415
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
    from bricksmith.graph.build import load_graph  # noqa: PLC0415 - keeps parser construction light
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
    proof = None if args.dry_run else _ladder(args)
    return apply_from_args(args, plan, graph, proof=proof)


def _spark_source(args: argparse.Namespace) -> FingerprintSource:
    """Return the fingerprint source over the selected context's Spark session."""
    from bricksmith.clients import Clients  # noqa: PLC0415 - heavy integrations load where used
    from bricksmith.runner.fingerprint_spark import SparkFingerprintSource  # noqa: PLC0415

    clients = Clients(context_from_args(args))
    return SparkFingerprintSource(clients.spark)


#: Returns the source ``run stale`` reads the current inputs from; tests replace it.
source_factory: Callable[[argparse.Namespace], FingerprintSource] = _spark_source


def _stale(args: argparse.Namespace) -> int:
    from bricksmith.cli.common import emit  # noqa: PLC0415 - keeps parser construction light
    from bricksmith.graph.build import load_graph  # noqa: PLC0415
    from bricksmith.runner.fingerprint import (  # noqa: PLC0415
        DEFAULT_DIR,
        FileFingerprintStore,
        compare,
        dependents,
        read_fingerprints,
        stale_plan,
    )

    store = FileFingerprintStore(args.dir or Path(args.project) / DEFAULT_DIR)
    record = store.load(args.run_id)
    if record is None:
        msg = f"no fingerprints were recorded for run {args.run_id} in {store.directory}"
        raise UsageError(msg)
    rewritten = compare(record, read_fingerprints(record.inputs, source_factory(args)))
    listed = dependents(record.plan, rewritten)
    plan = None
    if listed:
        graph = load_graph(args.project, context=context_from_args(args))
        plan = stale_plan(record.plan, [d.task_id for d in listed], graph)
        if args.out:
            Path(args.out).write_text(plan.to_json(), encoding="utf-8")
    lines = [f"run      {args.run_id}  inputs fingerprinted {record.taken}"]
    lines += [f"rewritten {c.physical}: {c.reason}" for c in rewritten] or ["no input was rewritten"]
    lines += [f"rerun    {d.task_id}{f'  period {d.period}' if d.period else ''}  ({d.because})" for d in listed]
    if plan is not None:
        where = f"saved to {args.out}" if args.out else "add --out FILE to save it"
        lines.append(f"plan     {plan.fingerprint}  {where}; run it with run apply --plan FILE --authorize OBJECT:OP")
    payload = {
        "dependents": [d.to_dict() for d in listed], "plan": plan.to_dict() if plan is not None else None,
        "rewritten": [c.to_dict() for c in rewritten], "run_id": args.run_id, "taken": record.taken,
    }  # fmt: skip
    emit(args, payload, "\n".join(lines))
    return EXIT_VALIDATION if listed else EXIT_OK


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


def _preflight(args: argparse.Namespace) -> int:
    from bricksmith.cli.common import emit  # noqa: PLC0415 - keeps parser construction light
    from bricksmith.runner.io import default_table_io  # noqa: PLC0415
    from bricksmith.runner.queue_preflight import PreflightReport, preflight_plan  # noqa: PLC0415
    from bricksmith.runner.validate import reader_for  # noqa: PLC0415

    plans, _ = plans_from_args(args)
    if any(plan.errors for plan in plans):
        write_or_emit_plans(args, plans, None)
        return EXIT_VALIDATION
    context = context_from_args(args)
    reader = reader_for(default_table_io(context, project_root=args.project))
    access = _connection_access(context) if any(_externals(plan) for plan in plans) else None
    reports = [preflight_plan(plan, reader=reader, access=access) for plan in plans]
    report = PreflightReport(
        tuple(finding for item in reports for finding in item.findings),
        tuple(dict.fromkeys(side for item in reports for side in item.not_checked)),
    )
    emit(args, report.to_dict(), "\n".join(report.lines()))
    return EXIT_OK if report.ok else EXIT_VALIDATION


def _externals(plan: Plan) -> bool:
    from bricksmith.tasks.declaration import EXTERNAL  # noqa: PLC0415

    return any(read.kind == EXTERNAL for entry in plan.to_run for read in entry.reads)


def _connection_access(context: ExecutionContext) -> ConnectionAccess | None:
    """Return the workspace's connection access, or ``None`` (reported as not checked) without a workspace."""
    from bricksmith.errors import ConfigError, MissingExtraError  # noqa: PLC0415
    from bricksmith.runner import queue_preflight_uc  # noqa: PLC0415 - the SDK loads only here

    try:
        return queue_preflight_uc.connect(context)
    except (ConfigError, MissingExtraError):
        return None


def _waive_option(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--waive-proof",
        metavar="REASON",
        help="on paid compute (an environment other than free), run without the proof ladder (a plan proof from "
        "run apply --dry-run, a slice proof from run apply --slice) for this code revision; the reason is recorded "
        "in .bricksmith/proofs/ledger.json and shown in the report",
    )


def _register_stale(commands: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    stale = commands.add_parser(
        "stale",
        help="compare the inputs a queued run opened with against their current state and plan the minimal rerun; "
        "exit 1 when something is stale; reads only",
        parents=[global_parent()],
    )
    stale.add_argument("run_id", help="the queued run whose recorded input fingerprints to compare")
    stale.add_argument("--project", default=".", help="project root holding bricksmith.toml (default: .)")
    stale.add_argument(
        "--dir",
        metavar="DIR",
        help="where the fingerprint records are kept (default: PROJECT/.bricksmith/fingerprints)",
    )
    stale.add_argument("--out", help="write the rerun plan JSON to this file; run it with run apply --plan")
    stale.set_defaults(handler=_stale)


def _per_class(values: list[str], option: str, kind: type[float]) -> dict[str, float]:
    """Parse ``[CLASS=]VALUE`` options; a bare value is the default class's."""
    from bricksmith.runner.simulate import DEFAULT_CLASS  # noqa: PLC0415 - keeps parser construction light

    parsed: dict[str, float] = {}
    for value in values:
        name, _, number = value.rpartition("=")
        try:
            parsed[name.strip() or DEFAULT_CLASS] = kind(number)
        except ValueError:
            msg = f"{option} expects [CLASS=]NUMBER, got {value!r}"
            raise UsageError(msg) from None
    return parsed


def _usage_lines(result: SimulationResult) -> list[str]:
    lines: list[str] = []
    for usage in result.classes:
        cost = "" if usage.cost is None else f"  cost {usage.cost:.2f}"
        lines.append(
            f"class    {usage.worker_class}  workers {usage.workers}  worker {usage.worker_hours:.2f}h  "
            f"startup {usage.startup_hours:.2f}h  busy {usage.busy_hours:.2f}h  idle {usage.idle_hours:.2f}h{cost}"
        )
    return lines


def _launcher_settings(args: argparse.Namespace, plan: Plan, observed: Observation) -> LauncherSettings:
    from bricksmith.runner.launcher import ClassPolicy, LauncherSettings  # noqa: PLC0415 - keeps parser light
    from bricksmith.runner.simulate import measured_startup  # noqa: PLC0415

    if args.ceiling is None:
        msg = "--elastic needs --ceiling PER_HOUR, the cost per hour the workers may never exceed"
        raise UsageError(msg)
    rates = _per_class(args.rate, "--rate", float)
    most = {name: int(n) for name, n in _per_class(args.max_workers, "--max-workers", int).items()}
    startups = measured_startup(plan, observed)
    policies = {
        name: ClassPolicy(args.startup if args.startup is not None else startup, rates.get(name, 0.0), most.get(name))
        for name, startup in startups.items()
    }
    return LauncherSettings(args.ceiling, policies)


def _simulate(args: argparse.Namespace) -> int:
    from bricksmith.cli.common import emit, read_input  # noqa: PLC0415 - keeps parser construction light
    from bricksmith.ops.runlog import DEFAULT_PATH, read_runs  # noqa: PLC0415
    from bricksmith.runner.simulate import Settings, estimates, observe, simulate  # noqa: PLC0415

    store = Path(args.log) if args.log else Path(args.project) / DEFAULT_PATH
    log = read_input(store, read_runs)
    run = log.get(args.run) if args.run else next(iter(log.runs), None)
    if run is None:
        msg = f"no run {args.run} in {store}" if args.run else f"no run recorded in {store}"
        raise UsageError(msg)
    if args.elastic is False and (args.ceiling is not None or args.max_workers):
        msg = "--ceiling and --max-workers apply only with --elastic"
        raise UsageError(msg)
    plan, observed, durations = read_input(args.plan, read_plan), observe(run), estimates(log, run.run_id)
    workers = {name: int(count) for name, count in _per_class(args.workers, "--workers", int).items()}
    launcher = _launcher_settings(args, plan, observed) if args.elastic else None
    if launcher is not None:
        most = {n: p.max_workers for n, p in launcher.classes.items() if p.max_workers is not None}
        workers = {**most, **workers}
    settings = Settings(workers, args.startup, _per_class(args.rate, "--rate", float), args.max_weight)
    result = simulate(plan, observed, durations, settings)
    recorded = result.recorded_wall_seconds
    lines = [f"run      {result.run_id}  simulated wall {result.wall_seconds:.0f}s"]
    if recorded is None or result.deviation is None:
        lines.append("recorded wall unknown: the run log holds no end for this run")
    else:
        verdict = "within" if result.within_tolerance else "outside"
        lines.append(f"recorded wall {recorded:.0f}s  deviation {result.deviation:+.1%} ({verdict} the tolerance)")
    lines += _usage_lines(result)
    if result.unrecorded:
        lines.append("estimated (not recorded): " + ", ".join(result.unrecorded))
    if launcher is None:
        emit(args, result.to_dict(), "\n".join(lines))
        return EXIT_OK
    grown = simulate(plan, observed, durations, settings, launcher=launcher)
    peak = grown.peak_cost_per_hour or 0.0
    lines.append(
        f"elastic  wall {grown.wall_seconds:.0f}s ({grown.wall_seconds - result.wall_seconds:+.0f}s)  "
        f"idle {grown.idle_hours:.2f}h ({grown.idle_hours - result.idle_hours:+.2f}h)  "
        f"peak {peak:.2f}/h of ceiling {launcher.ceiling_per_hour:.2f}/h"
    )
    lines += ["elastic " + line.removeprefix("class   ") for line in _usage_lines(grown)]
    emit(args, {"elastic": grown.to_dict(), "fixed": result.to_dict()}, "\n".join(lines))
    return EXIT_OK


def _engine_routing(args: argparse.Namespace) -> int:
    from bricksmith.cli.common import emit, read_input  # noqa: PLC0415 - keeps parser construction light
    from bricksmith.ops.runlog import DEFAULT_PATH, RunLog, read_runs  # noqa: PLC0415
    from bricksmith.runner.ceiling import TaskCeilings  # noqa: PLC0415
    from bricksmith.runner.engine_routing import EngineClass, compare, decide, from_runs  # noqa: PLC0415
    from bricksmith.runner.launcher import ClassPolicy, LauncherSettings  # noqa: PLC0415
    from bricksmith.runner.schedule import history_from_runs  # noqa: PLC0415
    from bricksmith.runner.simulate import estimates, measured_startup, observe  # noqa: PLC0415

    if args.ceiling is not None and not (args.run and args.plan):
        msg = "--ceiling replays a recorded run: name it with --run RUN_ID (not a slice run) and its --plan"
        raise UsageError(msg)
    out = Path(args.out) if args.out else None
    if out is not None and out.exists():
        msg = f"{out} already exists: the proposal file is never overwritten"
        raise UsageError(msg)
    store = Path(args.log) if args.log else Path(args.project) / DEFAULT_PATH
    log = read_input(store, read_runs)
    slices = {args.standard_run, args.accelerated_run}
    ceilings = TaskCeilings.from_history(history_from_runs(RunLog([r for r in log.runs if r.run_id not in slices])))
    measurements, skipped = from_runs(log, args.standard_run, args.accelerated_run, ceilings)
    engine = EngineClass(args.engine_class, args.factor)
    routing = decide(measurements, args.rate, engine, standard=args.standard_class)
    lines = [routing.table(), *(f"{task}  {line}" for task, line in routing.ops_lines().items())]
    lines += [f"left out: {task} ({why})" for task, why in sorted(skipped.items())]
    payload: dict[str, object] = {"left_out": skipped, "proposal": routing.to_dict()}
    if out is not None:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(routing.to_json(), encoding="utf-8")
        lines.append(f"proposal written to {out}; put each ops line into its task after review")
    else:
        lines.append("preview only: nothing was written (--out FILE writes the proposal file)")
    if args.ceiling is not None:
        run = log.get(args.run)
        if run is None:
            msg = f"no run {args.run} in {store}"
            raise UsageError(msg)
        plan, observed = read_input(args.plan, read_plan), observe(run)
        startups = measured_startup(plan, observed)
        classes = {
            name: ClassPolicy(
                args.startup if args.startup is not None else startup, args.rate if name == args.standard_class else 0.0
            )
            for name, startup in startups.items()
        }
        launcher = LauncherSettings(args.ceiling, classes)
        both = compare(plan, observed, estimates(log, run.run_id), routing, launcher)
        verdict = "no more" if both.no_more_costly else "MORE"
        lines.append(
            f"simulator  without {both.without.cost or 0.0:.2f}  with routing {both.with_routing.cost or 0.0:.2f}  "
            f"({verdict} costly)"
        )
        payload["simulator"] = both.to_dict()
    emit(args, payload, "\n".join(lines))
    return EXIT_OK


def _startup(args: argparse.Namespace) -> int:
    from bricksmith.cli.common import emit  # noqa: PLC0415 - keeps parser construction light
    from bricksmith.ops.runlog import DEFAULT_PATH  # noqa: PLC0415
    from bricksmith.runner.startup import read_worker_startups, startup_report  # noqa: PLC0415

    store = Path(args.log) if args.log else Path(args.project) / DEFAULT_PATH
    if not store.is_file():
        msg = f"no run log at {store}"
        raise UsageError(msg)
    found = read_worker_startups(store, args.run)
    report = startup_report(found.workers, skipped=found.skipped)
    emit(args, report.to_dict(), "\n".join(report.lines()))
    return EXIT_OK


def _register_startup(commands: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    startup = commands.add_parser(
        "startup",
        help="report how long queue workers took to start, by phase (submit, compute ready, environment installed, "
        "first claim): median and 90th percentile per worker class, from the run log; writes nothing",
        parents=[global_parent()],
    )
    startup.add_argument("--project", default=".", help="project root holding bricksmith.toml (default: .)")
    startup.add_argument("--run", metavar="RUN_ID", help="only the workers of this run (default: every run in the log)")
    startup.add_argument("--log", metavar="PATH", help="the run log store (default: PROJECT/.bricksmith/runlog/...)")
    startup.set_defaults(handler=_startup)


def _register_simulate(commands: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    simulate = commands.add_parser(
        "simulate",
        help="replay a recorded queue run's outcomes and worker startup under the queue's dispatch rules: wall time, "
        "worker, idle hours and cost per worker class; executes nothing",
        parents=[global_parent()],
    )
    simulate.add_argument("--plan", required=True, help="the plan file the run was queued from (run plan --out)")
    simulate.add_argument("--project", default=".", help="project root holding bricksmith.toml (default: .)")
    simulate.add_argument("--run", metavar="RUN_ID", help="the recorded run to replay (default: the most recent)")
    simulate.add_argument("--log", metavar="PATH", help="the run log store (default: PROJECT/.bricksmith/runlog/...)")
    simulate.add_argument(
        "--workers",
        action="append",
        default=[],
        metavar="[CLASS=]N",
        help="workers of a class (default: the workers the run recorded for it); repeat per class",
    )
    simulate.add_argument(
        "--startup", type=float, metavar="SECONDS", help="every worker's startup, instead of the recorded arrivals"
    )
    simulate.add_argument(
        "--rate", action="append", default=[], metavar="[CLASS=]PER_HOUR", help="cost per worker hour of a class"
    )
    simulate.add_argument("--max-weight", type=int, metavar="N", help="the running weight limit per class")
    simulate.add_argument(
        "--elastic",
        action="store_true",
        help="also replay with the elastic worker launcher and compare it with the fixed pool",
    )
    simulate.add_argument(
        "--ceiling", type=float, metavar="PER_HOUR", help="with --elastic: the cost per hour workers never exceed"
    )
    simulate.add_argument(
        "--max-workers",
        action="append",
        default=[],
        metavar="[CLASS=]N",
        help="with --elastic: the most workers of a class (also the fixed pool's size); repeat per class",
    )
    simulate.set_defaults(handler=_simulate)


def _register_engine_routing(commands: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    routing = commands.add_parser(
        "engine-routing",
        help="propose which tasks to route to an accelerated-engine worker class, from two recorded slice runs (one "
        "per class): both durations, both costs and the decision per task; previews by default, edits no task",
        parents=[global_parent()],
    )
    routing.add_argument("--project", default=".", help="project root holding bricksmith.toml (default: .)")
    routing.add_argument("--log", metavar="PATH", help="the run log store (default: PROJECT/.bricksmith/runlog/...)")
    routing.add_argument("--standard-run", required=True, metavar="RUN_ID", help="the slice run on the standard class")
    routing.add_argument(
        "--accelerated-run", required=True, metavar="RUN_ID", help="the slice run on the accelerated class"
    )
    routing.add_argument(
        "--factor",
        type=float,
        required=True,
        help="the accelerated class's rate per hour as a multiple of the standard",
    )
    routing.add_argument(
        "--rate", type=float, required=True, metavar="PER_HOUR", help="the standard class's cost per hour"
    )
    routing.add_argument("--standard-class", default="default", help="the standard worker class (default: default)")
    routing.add_argument("--engine-class", default="accelerated", help="the accelerated worker class name")
    routing.add_argument(
        "--out", metavar="FILE", help="write the proposal file here (never overwrites; no task is edited)"
    )
    routing.add_argument("--plan", help="with --ceiling: the plan file the replayed run was queued from")
    routing.add_argument("--run", metavar="RUN_ID", help="with --ceiling: the recorded run the simulator replays")
    routing.add_argument(
        "--ceiling",
        type=float,
        metavar="PER_HOUR",
        help="also replay --run elastically under this ceiling, with and without",
    )
    routing.add_argument("--startup", type=float, metavar="SECONDS", help="every worker's startup in that replay")
    routing.set_defaults(handler=_engine_routing)


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Register the ``run`` commands the module docstring lists."""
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
    _waive_option(apply)
    apply.set_defaults(handler=_apply)

    submit = commands.add_parser(
        "submit",
        help="run a saved load sheet as a one-off job on a named compute, its ceiling as the timeout; previews unless "
        "--apply",
        parents=[global_parent()],
    )
    submit.add_argument(
        "--project",
        default=".",
        type=project_root,
        help="project root holding bricksmith.toml (default: .)",
    )
    submit.add_argument("--sheet", required=True, metavar="FILE", help="a load sheet saved by run plan --sheet --out")
    submit.add_argument(
        "--compute",
        default="serverless",
        metavar="NAME",
        help="serverless (default) or a cluster declared under [bundle.clusters]; checked against the compute policy",
    )
    submit.add_argument(
        "--root", metavar="PATH", help="workspace path the project was deployed to (/Workspace/...); needed to apply"
    )
    submit.add_argument("--wheel", help="the wheel or requirement that carries bricksmith (default: [bundle] wheel)")
    submit.add_argument("--rate", type=float, metavar="PER_HOUR", help="cost per hour of the compute, to price the run")
    submit.add_argument(
        "--apply",
        action="store_true",
        help="upload the sheet under --root and submit the run; refused while a run of the same target is active",
    )
    _waive_option(submit)
    submit.set_defaults(handler=_submit)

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
    _waive_option(replay)
    replay.set_defaults(handler=_replay)

    _register_stale(commands)
    _register_simulate(commands)
    _register_engine_routing(commands)
    _register_startup(commands)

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

    preflight = commands.add_parser(
        "preflight",
        help="before a queue opens: compare declared output schemas with existing tables and check that the run "
        "identity may use every external connection the plan reads; metadata only, writes nothing",
        parents=[global_parent()],
    )
    add_selection_options(preflight)
    preflight.set_defaults(handler=_preflight)
