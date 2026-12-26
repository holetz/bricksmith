"""Shared command-line plumbing for ``bricksmith run`` and the deployed entrypoint."""

from __future__ import annotations

import json
import sys
import time
import tomllib
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from bricksmith.cli.common import context_from_args, emit
from bricksmith.errors import EXIT_OK, EXIT_RUN_FAILED, ConfigError, StalePlanError, UsageError
from bricksmith.params import expand_periods, parse_date, parse_period_argument, parse_segments
from bricksmith.plan.build import build_batch_plan, build_plan
from bricksmith.plan.fallback import WorkspaceInspector, resolve_read_fallback
from bricksmith.plan.model import Authorization, Plan
from bricksmith.runner.execute import RetryPolicy, apply_plan
from bricksmith.runner.io import default_table_io
from bricksmith.runner.project_ref import project_root
from bricksmith.runner.retry_class import DETERMINISTIC_CONDITIONS
from bricksmith.slicing import ALL, KEY_SLICE, with_slice

if TYPE_CHECKING:
    import argparse
    from collections.abc import Callable
    from datetime import date

    from bricksmith.context import ExecutionContext
    from bricksmith.graph.model import TaskGraph
    from bricksmith.plan.fallback import TableInspector
    from bricksmith.runner.inputs import InputInspector
    from bricksmith.runner.io import ExternalProvider, TableIO
    from bricksmith.runner.load import LoadSheet, WriteHistory
    from bricksmith.runner.metrics import SparkMetrics
    from bricksmith.runner.partial import PartialStore
    from bricksmith.runner.periods import PeriodInspector
    from bricksmith.runner.proof import LadderResult
    from bricksmith.runner.report import RunReport


def add_selection_options(parser: argparse.ArgumentParser) -> None:
    """Add the options that select tasks for a plan."""
    parser.add_argument(
        "--project",
        default=".",
        type=project_root,
        help="project root holding bricksmith.toml, or package:<name> for one inside an installed package (default: .)",
    )
    parser.add_argument("--task", action="append", default=[], help="root task id or pattern (default: all)")
    parser.add_argument("--include", action="append", default=[], help="keep only tasks matching this pattern")
    parser.add_argument("--exclude", action="append", default=[], help="drop tasks matching this pattern")
    parser.add_argument("--no-upstream", action="store_true", help="do not add the upstream closure")
    parser.add_argument("--downstream", action="store_true", help="add the downstream closure")
    parser.add_argument("--include-static", action="store_true", help="recompute static tasks in the closure")
    parser.add_argument("--partial", action="store_true", help="accept an incomplete closure (warnings, not errors)")
    parser.add_argument(
        "--period",
        default="",
        metavar="DATE|FIRST..LAST",
        help="reference date for period tasks (YYYY-MM-DD, normalised per task, lag not applied) or a range run "
        "once per period end, oldest first; default or empty: today, each task shifted back its lag",
    )
    parser.add_argument(
        "--skip-present",
        action="store_true",
        help="skip a period task whose period already has rows in its table (reads the table; writes nothing)",
    )
    parser.add_argument(
        "--batch",
        type=int,
        default=0,
        metavar="N",
        help="with a --period range: plan N periods per plan instead of one (ceil(periods/N) plans)",
    )
    parser.add_argument("--force", action="store_true", help="plan every period even when --skip-present finds rows")
    parser.add_argument(
        "--segment",
        action="append",
        default=[],
        metavar="DIMENSION=VALUE[,VALUE]",
        help="rebuild only these values of a period: each period task replaces the rows of its period holding them "
        "(repeat for another dimension); the period is recorded as partial until a full run",
    )
    parser.add_argument(
        "--stage",
        action="store_true",
        help="write every output to its staging name ([staging] in bricksmith.toml) and let later tasks of the run "
        "read it there; consumed tables do not change",
    )
    parser.add_argument(
        "--today",
        default="",
        metavar="DATE",
        help="the date a plan without --period resolves periods from (YYYY-MM-DD, each task shifted back its lag); "
        "default or empty: the current date. A deployed job passes its start date so every task agrees",
    )


def add_sheet_options(parser: argparse.ArgumentParser) -> None:
    """Add the options of a load sheet: ``--sheet``, ``--budget`` and ``--margin``."""
    parser.add_argument(
        "--sheet",
        action="store_true",
        help="print the load sheet instead of the plan: periods fresh and to build per task, the estimate from the "
        "run log, the ceiling and a verdict (run, reduce, do-not-run); reads rows, table history and Git, writes "
        "nothing. --out saves the sheet for run apply --sheet",
    )
    parser.add_argument(
        "--budget", type=float, metavar="SECONDS", help="with --sheet: the longest load accepted; caps the ceiling"
    )
    parser.add_argument(
        "--margin",
        type=float,
        default=2.0,
        metavar="FACTOR",
        help="with --sheet: the ceiling as a multiple of the estimate (default: 2.0)",
    )


def add_run_options(parser: argparse.ArgumentParser) -> None:
    """Add the options that control an application of a plan."""
    parser.add_argument("--dry-run", action="store_true", help="validate and list effects; execute nothing")
    parser.add_argument("--authorize", action="append", default=[], metavar="OBJECT:OP[,OP]", help="grant operations")
    parser.add_argument("--concurrency", type=int, help="maximum parallel tasks (default: the context's)")
    parser.add_argument(
        "--max-weight",
        type=int,
        metavar="N",
        help="maximum total weight of the running tasks (each task's ops weight, default 1); a heavier task runs alone",
    )
    parser.add_argument("--retries", type=int, default=0, help="extra attempts per failing task (default: 0)")
    parser.add_argument("--retry-delay", type=float, default=0.0, help="seconds before the first retry")
    parser.add_argument("--fail-fast", action="store_true", help="start no new task after a failure")
    parser.add_argument(
        "--no-input-check",
        action="store_true",
        help="do not inspect the declared inputs of each task before it runs (default: a task whose input is "
        "missing or empty for its period is blocked)",
    )
    parser.add_argument(
        "--spark-metrics",
        action="store_true",
        help="record per-task Spark resource metrics (CPU time, I/O, shuffle, spill, stages) in the report; a "
        "session without a classic SparkContext (serverless, Spark Connect) records why there are none",
    )
    parser.add_argument(
        "--slice",
        metavar="VALUES|@SET|all",
        help=f"run on part of the data: reads of the tables bricksmith.toml declares under [slice.tables] are "
        f"filtered to these values and their writes replace only them ({ALL}: everything; default: "
        f"{KEY_SLICE}, else the target's [slice.defaults] entry). An empty selection is an error",
    )
    parser.add_argument(
        "--rate",
        type=float,
        metavar="PER_HOUR",
        help="cost per hour of the compute: measures the run's cost as elapsed time times the rate, so the "
        "[ops.budgets] max_run_cost of bricksmith.toml stops the run (without it the ceiling is not enforced)",
    )
    parser.add_argument("--report", help="write the run report JSON to this file")
    parser.add_argument(
        "--reprocess", help="periods the run rewrote, for the stability check: a list (a,b) or ranges (first..last)"
    )


def period_steps(graph: TaskGraph, value: str) -> tuple[tuple[date | None, bool], ...]:
    """Return one ``(reference, exact)`` pair per plan the ``--period`` value asks for.

    Empty: one plan from today. A date: one plan with that reference. A ``first..last`` range: one
    exact plan per period end of the project's period types in the range, oldest first.
    """
    if not value.strip():
        return ((None, False),)
    window = parse_period_argument(value)
    if ".." not in value:
        return ((window.start, False),)
    declared = [node.metadata.get("period") for node in graph.tasks]
    types = {str(item["type"]) for item in declared if isinstance(item, dict)}  # pyright: ignore[reportUnknownArgumentType]
    ends = sorted({p.end for kind in types for p in expand_periods(window.start, window.end, kind)})
    if not ends:
        msg = f"--period {value}: no period of the project's period tasks ends in the range"
        raise UsageError(msg)
    return tuple((end, True) for end in ends)


#: Builds the inspector a target with ``read_fallback`` probes when a plan is made; tests replace it.
inspector_factory: Callable[[ExecutionContext], TableInspector] = WorkspaceInspector.from_context


def _clients_spark(context: ExecutionContext) -> Any:  # noqa: ANN401 - a Spark session factory
    from bricksmith.clients import Clients  # noqa: PLC0415 - heavy integrations load where used

    return Clients(context).spark


#: Returns the Spark session (or a factory for one) a table-backed partial-period ledger uses; tests replace it.
ledger_spark: Callable[[ExecutionContext], Any] = _clients_spark


def partial_store(args: argparse.Namespace, table_io: TableIO | None = None) -> PartialStore:
    """Return the project's partial-period ledger: the table ``[periods] partial_ledger`` names, else the JSON file.

    The logical table name resolves through the run's target naming, like a task output. The table ledger
    reuses the Spark session of ``table_io`` when it has one, else :data:`ledger_spark` of the context.
    """
    from bricksmith.runner.partial import PartialLedger, TablePartialLedger, ledger_setting  # noqa: PLC0415

    project = getattr(args, "project", ".")
    name = ledger_setting(project)
    if name is None:
        return PartialLedger.of_project(project)
    from bricksmith.graph.build import graph_naming  # noqa: PLC0415 - only with a table ledger
    from bricksmith.tasks.project import load_project  # noqa: PLC0415

    context = context_from_args(args)
    physical = graph_naming(load_project(project), context).physical(name)
    if table_io is not None and hasattr(type(table_io), "spark"):
        return TablePartialLedger(physical, lambda: table_io.spark)  # type: ignore[attr-defined]
    return TablePartialLedger(physical, ledger_spark(context))


def presence_inspector(args: argparse.Namespace, table_io: TableIO | None) -> PeriodInspector | None:
    """Return the inspector ``--skip-present`` consults (the given table I/O, else the Spark backend), else ``None``."""
    if not getattr(args, "skip_present", False) or getattr(args, "force", False):
        return None
    from bricksmith.runner.partial import PartialAwareInspector  # noqa: PLC0415 - only with --skip-present
    from bricksmith.runner.periods import inspector_of  # noqa: PLC0415

    inner = inspector_of(table_io or default_table_io(context_from_args(args)))
    partial = partial_store(args, table_io).periods()
    return PartialAwareInspector(inner, partial) if partial else inner


def gap_inspector(args: argparse.Namespace) -> PeriodInspector:
    """Return the inspector ``run gaps`` reads with: the Spark backend of the explicit context."""
    from bricksmith.runner.periods import inspector_of  # noqa: PLC0415 - only for run gaps

    return inspector_of(default_table_io(context_from_args(args)))


def plans_from_args(args: argparse.Namespace, table_io: TableIO | None = None) -> tuple[tuple[Plan, ...], TaskGraph]:
    """Load the graph with the explicit context and build the plans of the selection options, one per period.

    ``--skip-present`` inspects ``table_io`` (default: the Spark backend of the context) for written periods.
    When the target declares ``read_fallback``, each plan's unproduced reads are bound to the first read
    level whose table exists, probed through :data:`inspector_factory`.
    """
    from bricksmith.graph.build import load_graph  # noqa: PLC0415 - keeps parser construction light

    segments = parse_segments(getattr(args, "segment", None) or ())
    if segments and getattr(args, "skip_present", False):
        msg = "--segment rebuilds part of a period; it does not combine with --skip-present"
        raise UsageError(msg)
    if segments and getattr(args, "stage", False):
        msg = "--segment rebuilds part of a consumed table; it does not combine with --stage, which leaves it as it was"
        raise UsageError(msg)
    context = context_from_args(args)
    graph = load_graph(args.project, context=context)
    inspector = presence_inspector(args, table_io)
    today_text = getattr(args, "today", "").strip()
    today = parse_date(today_text, "--today") if today_text else None
    options: dict[str, Any] = {
        "roots": args.task,
        "include": args.include,
        "exclude": args.exclude,
        "upstream": not args.no_upstream,
        "downstream": args.downstream,
        "include_static": args.include_static,
        "partial": args.partial,
        "today": today,
        "inspector": inspector,
        "segments": segments,
    }
    if getattr(args, "stage", False):
        from bricksmith.staging import load_staging  # noqa: PLC0415 - only for a staged run

        options["staging"] = load_staging(args.project)
    steps = period_steps(graph, getattr(args, "period", ""))
    batch = getattr(args, "batch", 0)
    if batch < 0 or (batch and ".." not in getattr(args, "period", "")):
        msg = "--batch takes a positive number and needs a --period range (first..last)"
        raise UsageError(msg)
    if batch:
        groups = [steps[i : i + batch] for i in range(0, len(steps), batch)]
        plans: tuple[Plan, ...] = tuple(
            build_batch_plan(graph, [ref for ref, _ in group if ref is not None], **options) for group in groups
        )
    else:
        plans = tuple(build_plan(graph, period=reference, period_exact=exact, **options) for reference, exact in steps)
    if graph.read_levels:
        tables = inspector_factory(context)
        plans = tuple(resolve_read_fallback(plan, graph, tables) for plan in plans)
    return plans, graph


def _spark_history(io: TableIO) -> WriteHistory:
    from bricksmith.runner.load import SparkWriteHistory  # noqa: PLC0415 - only for a load sheet

    if not hasattr(type(io), "spark"):
        msg = f"{type(io).__name__} has no table history; run plan --sheet needs the Spark backend"
        raise UsageError(msg)
    return SparkWriteHistory(lambda: io.spark)  # type: ignore[attr-defined]


#: Builds the write history a load sheet reads from the table I/O of the explicit context; tests replace it.
history_factory: Callable[[TableIO], WriteHistory] = _spark_history


def load_sheet_from_args(args: argparse.Namespace) -> LoadSheet:
    """Build the plans of the selection options and their load sheet; reads rows, history and Git, writes nothing."""
    from bricksmith.runner.load import build_load_sheet, git_code_check  # noqa: PLC0415 - only for a load sheet
    from bricksmith.runner.partial import PartialAwareInspector  # noqa: PLC0415
    from bricksmith.runner.periods import inspector_of  # noqa: PLC0415

    if args.skip_present or args.force:
        msg = "--sheet decides which periods are fresh itself; drop --skip-present and --force"
        raise UsageError(msg)
    plans, graph = plans_from_args(args)
    if any(plan.errors for plan in plans):
        msg = "the plan has errors; run plan without --sheet lists them"
        raise UsageError(msg)
    io = default_table_io(context_from_args(args))
    partial = partial_store(args, io).periods()
    presence = inspector_of(io)
    return build_load_sheet(
        plans,
        graph,
        history=history_factory(io),
        code_changed=git_code_check(args.project),
        durations=past_durations(args.project),
        presence=PartialAwareInspector(presence, partial) if partial else presence,
        budget=args.budget,
        margin=args.margin,
    )


def _seconds(value: float | None) -> str:
    return "unknown" if value is None else f"{value:.0f} s"


def write_or_emit_sheet(args: argparse.Namespace, sheet: LoadSheet, out: str | None) -> None:
    """Save the sheet to ``out`` when given, and print it (JSON with ``--json``)."""
    if out:
        Path(out).write_text(sheet.to_json(), encoding="utf-8")
    lines = [
        f"{t.task_id}  asked {t.asked}  fresh {t.fresh}  build {t.build}  estimate {_seconds(t.estimate_seconds)}"
        for t in sheet.tasks
    ]
    lines.extend(f"      {p.state:5} {p.period or '-'}  {p.reason}" for t in sheet.tasks for p in t.periods)
    lines.append(f"estimate {_seconds(sheet.estimate_seconds)}  ceiling {_seconds(sheet.ceiling_seconds)}")
    if sheet.unmeasured:
        lines.append(f"unmeasured {', '.join(sheet.unmeasured)}")
    lines.append(f"verdict  {sheet.verdict}: {sheet.reason}")
    emit(args, sheet.to_dict(), "\n".join(lines))


def sheet_plans(args: argparse.Namespace) -> tuple[LoadSheet, TaskGraph]:
    """Read the ``--sheet`` file of ``run apply`` and load the graph its plans are checked against."""
    from bricksmith.graph.build import load_graph  # noqa: PLC0415 - keeps parser construction light
    from bricksmith.runner.load import LoadSheet  # noqa: PLC0415 - only with --sheet

    chosen = (args.plan, args.period, args.today, args.skip_present, args.batch, getattr(args, "segment", None))
    if any(chosen) or getattr(args, "stage", False):
        msg = "--sheet carries its plans; it does not combine with --plan, --period, --today, --skip-present, --batch"
        msg += ", --segment or --stage"
        raise UsageError(msg)
    sheet = LoadSheet.from_json(Path(args.sheet).read_text(encoding="utf-8"))
    check_sheet_staging(sheet, args.project)
    return sheet, load_graph(args.project, context=context_from_args(args))


def plan_from_args(args: argparse.Namespace) -> tuple[Plan, TaskGraph]:
    """Build the one plan of the selection options; a ``--period`` range is refused here."""
    plans, graph = plans_from_args(args)
    if len(plans) != 1:
        msg = "--period takes one date here; a range runs one plan per period with run plan or run apply"
        raise UsageError(msg)
    return plans[0], graph


def selected_plans(args: argparse.Namespace, table_io: TableIO | None = None) -> tuple[tuple[Plan, ...], TaskGraph]:
    """Return the reviewed ``--plan`` file, or the plans of the selection options."""
    if not args.plan:
        return plans_from_args(args, table_io)
    chosen = (args.period, args.today, args.skip_present, args.batch, getattr(args, "segment", None))
    if any(chosen) or getattr(args, "stage", False):
        msg = (
            "--period, --today, --skip-present, --batch, --segment, --stage select a new plan; "
            "a reviewed --plan already carries its period, segments and staging"
        )
        raise UsageError(msg)
    from bricksmith.graph.build import load_graph  # noqa: PLC0415 - keeps parser construction light

    plan = read_plan(args.plan)
    check_staging_rule(plan, args.project)
    return (plan,), load_graph(args.project, context=context_from_args(args))


def check_staging_rule(plan: Plan, project: Path | str) -> None:
    """Refuse a reviewed staged plan whose recorded staging rule is no longer the project's ``[staging]``."""
    if not plan.selection.staging:
        return
    from bricksmith.staging import load_staging  # noqa: PLC0415 - only for a staged plan

    if dict(plan.selection.staging) != load_staging(project).to_dict():
        msg = "stale plan: [staging] in bricksmith.toml changed since the staged plan was made; plan again"
        raise StalePlanError(msg)


def check_sheet_staging(sheet: LoadSheet, project: Path | str) -> None:
    """Refuse a load sheet carrying a staged plan whose recorded staging rule is no longer the project's."""
    for plan in sheet.plans:
        check_staging_rule(plan, project)


def read_plan(path: str) -> Plan:
    """Read a plan file."""
    return Plan.from_json(Path(path).read_text(encoding="utf-8"))


def grants_from(values: list[str]) -> list[Authorization]:
    """Parse ``OBJECT:OP[,OP]`` options."""
    grants = []
    for value in values:
        physical, _, operations = value.rpartition(":")
        if not physical or not operations:
            msg = f"--authorize expects OBJECT:OPERATION[,OPERATION], got {value!r}"
            raise UsageError(msg)
        grants.append(Authorization(physical, tuple(sorted(operations.split(",")))))
    return grants


def run_summary(report: RunReport) -> str:
    """Return one line per task plus the counts."""
    lines: list[str] = []
    for r in report.results:
        period = f"  period {r.period}" if r.period else ""
        marked = "  (not representative: combines partitions under a slice)" if not r.representative else ""
        lines.append(f"{r.state:10} {r.task_id}  {r.reason}{period}{marked}".rstrip())
        if r.error:  # a job log shows only this text, so the cause of a failure must be in it
            lines.append(f"           {r.error.get('type', 'error')}: {r.error.get('message', '')}")
        if r.stability:
            from bricksmith.monitor.stability.hook import summary_line  # noqa: PLC0415 - only when checks ran

            lines += [summary_line(s) for s in r.stability]
        if r.model_monitoring:
            from bricksmith.monitor.model.hook import summary_line as model_line  # noqa: PLC0415 - only when checks ran

            lines += [model_line(m) for m in r.model_monitoring]
    counts = report.to_dict()["counts"]
    assert isinstance(counts, dict)  # noqa: S101 - narrowing for the type checker
    lines.append(", ".join(f"{k}={v}" for k, v in counts.items() if v))
    return "\n".join(lines)


def staged_summary(plan: Plan, report: RunReport, *, dry_run: bool) -> str:
    """Return one ``staged`` line per staging table a succeeded task of a real run wrote (consumed -> staging)."""
    selection = getattr(plan, "selection", None)  # a stand-in plan may carry no selection
    if dry_run or not getattr(selection, "staging", ()):
        return ""
    from bricksmith.runner.report import SUCCEEDED  # noqa: PLC0415 - keeps parser construction light

    succeeded = {r.task_id for r in report.results if r.state == SUCCEEDED}
    lines = [
        f"\nstaged     {t.staged_from} -> {t.physical}"
        for e in plan.to_run
        if e.task_id in succeeded
        for t in e.targets
        if t.staged_from
    ]
    return "".join(lines)


def reprocess_periods(value: str | None) -> tuple[str, ...]:
    """Return the periods (or ``first..last`` ranges) of the ``--reprocess`` option, in order."""
    return tuple(p.strip() for p in (value or "").split(",") if p.strip())


def _inspector(io: TableIO) -> InputInspector:
    """Return the input guard's Spark inspector over the default table I/O's session (created on first use)."""
    from bricksmith.runner.inputs_spark import SparkInputInspector  # noqa: PLC0415 - heavy integrations load where used

    return SparkInputInspector(lambda: io.spark)  # type: ignore[attr-defined]


def spark_metrics_of(io: TableIO) -> SparkMetrics:
    """Return the per-task metrics collector over the table I/O's Spark session (resolved when a task starts)."""
    from bricksmith.runner.metrics import SparkMetrics  # noqa: PLC0415 - only with --spark-metrics

    return SparkMetrics(lambda: io.spark)  # type: ignore[attr-defined]


def past_durations(project: Path | str) -> dict[str, float] | None:
    """Return the task durations estimated from the project's run log; ``None``: no success yet, or not readable."""
    from bricksmith.ops.runlog import DEFAULT_PATH, read_runs  # noqa: PLC0415 - only when a plan is applied
    from bricksmith.runner.schedule import durations_from_runs  # noqa: PLC0415

    try:
        log = read_runs(Path(project) / DEFAULT_PATH)
    except OSError as error:  # the durations only order the tasks: a run does not need them
        sys.stderr.write(f"the run log could not be read ({type(error).__name__}): the tasks run in plan order\n")
        return None
    return durations_from_runs(log) or None


def deterministic_conditions(project: Path | str) -> tuple[str, ...]:
    """Return the default deterministic error conditions plus ``[run] deterministic_errors`` of the project."""
    path = Path(project) / "bricksmith.toml"
    if not path.is_file():
        return DETERMINISTIC_CONDITIONS
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as error:
        msg = f"bricksmith.toml is not valid TOML: {error}"
        raise ConfigError(msg) from None
    run = data.get("run", {})
    if not isinstance(run, dict):
        msg = "bricksmith.toml: [run] must be a table"
        raise ConfigError(msg)
    extra = run.get("deterministic_errors", [])  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
    if not isinstance(extra, list) or not all(isinstance(c, str) and c.strip() for c in extra):  # pyright: ignore[reportUnknownVariableType]
        msg = "bricksmith.toml: [run] deterministic_errors must be a list of error condition names"
        raise ConfigError(msg)
    added = tuple(str(c).strip().upper() for c in extra)  # pyright: ignore[reportUnknownVariableType, reportUnknownArgumentType]
    return tuple(dict.fromkeys((*DETERMINISTIC_CONDITIONS, *added)))


def run_cost_limit(
    args: argparse.Namespace, start: float | None = None
) -> tuple[float | None, Callable[[], float] | None]:
    """Return the run's cost ceiling (``[ops.budgets] max_run_cost``) and its measure.

    The measure is elapsed time times ``--rate``, counted from ``start`` (a monotonic time; default now).

    Without a declared ceiling, or on a dry run, there is nothing to enforce. A declared ceiling without ``--rate`` has
    nothing to measure against: it is reported on stderr as not enforced and the run goes on.
    """
    from bricksmith.ops.budgets import load_ops_config  # noqa: PLC0415 - only for a run that applies a plan

    rate = getattr(args, "rate", None)
    if rate is not None and not rate > 0:
        msg = f"--rate must be a positive cost per hour, got {rate:g}"
        raise UsageError(msg)
    ceiling = None if args.dry_run else load_ops_config(args.project).budgets.max_run_cost
    if ceiling is None:
        return None, None
    if rate is None:
        sys.stderr.write(f"max_run_cost {ceiling:g} declared but not enforced: give --rate to measure the run's cost\n")
        return None, None
    start = time.monotonic() if start is None else start
    return ceiling, lambda: (time.monotonic() - start) / 3600 * rate


def apply_from_args(  # noqa: PLR0913 - the run's sources and its ceiling
    args: argparse.Namespace,
    plan: Plan,
    graph: TaskGraph,
    table_io: TableIO | None = None,
    externals: ExternalProvider | None = None,
    *,
    ceiling: float | None = None,
    proof: LadderResult | None = None,
    cost_start: float | None = None,
) -> int:
    """Authorize, validate and run ``plan``; print and optionally save the report; return the exit code.

    With a ``ceiling`` (seconds) no task starts once it has passed, and a run it stopped fails; the same holds for the
    cost ceiling of :func:`run_cost_limit`. A ``proof`` (the
    ladder the paid load passed or was waived) is shown in the summary and carried in the report.
    """
    resolved = context_from_args(args)
    context = with_slice(resolved, args.project, getattr(args, "slice", None))
    grants = grants_from(args.authorize)
    reviewed = plan.authorize(*grants) if grants else plan
    io = table_io or default_table_io(context, project_root=args.project)
    cost_ceiling, measured_cost = run_cost_limit(args, cost_start)
    report = apply_plan(
        reviewed,
        graph,
        project_root=args.project,
        execution=context,
        table_io=io,
        input_inspector=None if table_io is not None or getattr(args, "no_input_check", False) else _inspector(io),
        concurrency=args.concurrency,
        retry=RetryPolicy(args.retries + 1, args.retry_delay, deterministic=deterministic_conditions(args.project)),
        dry_run=args.dry_run,
        fail_fast=args.fail_fast,
        externals=externals,
        reprocess=reprocess_periods(getattr(args, "reprocess", None)),
        durations=past_durations(args.project),
        max_weight=getattr(args, "max_weight", None),
        spark_metrics=spark_metrics_of(io) if getattr(args, "spark_metrics", False) else None,
        ceiling=ceiling,
        cost_ceiling=cost_ceiling,
        measured_cost=measured_cost,
    )
    if proof is not None:
        report = replace(report, proof=proof.to_dict())
    if args.report:
        Path(args.report).write_text(report.to_json(), encoding="utf-8")
    summary = run_summary(report)
    if proof is not None:
        summary += f"\n{proof.line()}"
    summary += staged_summary(reviewed, report, dry_run=args.dry_run)
    chosen = context.slice if context is not resolved else None
    if chosen is not None:
        named = f"  ({chosen.selection})" if chosen.selection.startswith("@") else ""
        summary += f"\nslice      {chosen.dimension}={chosen.label()}{named}"
    if not args.dry_run:
        from bricksmith.runner.partial import record_partial_periods  # noqa: PLC0415 - after a run

        ledger = partial_store(args, io)
        partial = record_partial_periods(reviewed, report, ledger)
        summary += "".join(f"\npartial    {p.task_id}  period {p.period}  {p.label()}" for p in partial)
        summary += f"\nledger     {ledger.source}" if partial else ""
    emit(args, report.to_dict(), summary)
    stopped = any(r.reason.startswith(("ceiling of ", "cost ceiling of ")) for r in report.results)
    return EXIT_OK if report.ok and not stopped else EXIT_RUN_FAILED


def apply_plans(  # noqa: PLR0913 - the run's sources and its ceiling
    args: argparse.Namespace,
    plans: tuple[Plan, ...],
    graph: TaskGraph,
    table_io: TableIO | None = None,
    externals: ExternalProvider | None = None,
    *,
    ceiling: float | None = None,
    proof: LadderResult | None = None,
) -> int:
    """Apply ``plans`` in order (a ``--period`` range, oldest first); stop at the first that does not succeed.

    A ``ceiling`` (seconds) bounds the whole sequence: each plan gets what is left of it, and none starts after it. The
    cost ceiling bounds it too: one cost clock starts with the sequence, so each plan measures from the first.
    """
    if len(plans) > 1 and args.report:
        msg = "--report keeps one run; give --period one date per run to keep each report"
        raise UsageError(msg)
    began = time.monotonic()
    deadline = began + ceiling if ceiling is not None else None
    for plan in plans:
        left = deadline - time.monotonic() if deadline is not None else None
        if left is not None and left <= 0:
            sys.stderr.write(f"ceiling of {ceiling:g} s reached before period {_label(plan)}\n")
            return EXIT_RUN_FAILED
        code = apply_from_args(args, plan, graph, table_io, externals, ceiling=left, proof=proof, cost_start=began)
        if code != EXIT_OK:
            return code
    return EXIT_OK


def write_or_emit_plans(args: argparse.Namespace, plans: tuple[Plan, ...], out: str | None) -> None:
    """Save and print one plan, or print the plans of a ``--period`` range (a JSON list with ``--json``)."""
    if len(plans) == 1:
        write_or_emit_plan(args, plans[0], out)
        return
    if out:
        msg = "--out keeps one plan; give --period one date to save a plan"
        raise UsageError(msg)
    if args.json:
        sys.stdout.write(json.dumps([plan.to_dict() for plan in plans], indent=2, sort_keys=True) + "\n")
        return
    for plan in plans:
        sys.stdout.write(f"period {_label(plan)}\n")
        write_or_emit_plan(args, plan, None)


def _label(plan: Plan) -> str:
    """Return the period of a plan, or the first and last end of a batch plan."""
    batch = plan.selection.batch
    return f"{batch[0]}..{batch[-1]}" if batch else plan.selection.period


def write_or_emit_plan(args: argparse.Namespace, plan: Plan, out: str | None) -> None:
    """Save the plan to ``out`` when given, and print it (JSON with ``--json``)."""
    if out:
        Path(out).write_text(plan.to_json(), encoding="utf-8")
    lines = [
        f"{e.action:5} {e.task_id}  [{e.selected_by}] {e.reason}{f'  period {e.period.key}' if e.period else ''}"
        f"{f'  slice {e.slice_mode}' if e.slice_mode else ''}"
        for e in plan.entries
    ]
    lines.extend(
        f"      -> {t.physical} ({', '.join(t.operations)}){' protected' if t.protected else ''}"
        f"{f'  stages {t.staged_from}' if t.staged_from else ''}"
        for e in plan.to_run
        for t in e.targets
    )
    lines.extend(f"      <- {r.physical} (read from {r.level})" for e in plan.to_run for r in e.reads if r.level)
    lines.extend(f"      <- {r.physical} (staged)" for e in plan.to_run for r in e.reads if r.staged_from)
    lines.extend(f"{i.severity}[{i.code}]: {i.message}" for i in plan.issues)
    lines.append(f"fingerprint {plan.fingerprint}")
    if args.json:
        sys.stdout.write(json.dumps(plan.to_dict(), indent=2, sort_keys=True) + "\n")
    else:
        emit(args, plan.to_dict(), "\n".join(lines))
