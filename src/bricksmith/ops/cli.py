"""The ``ops`` command group: ``report``, ``diagnose``, ``readiness``, ``watch``, ``explain``, ``calibrate``, etc."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from bricksmith.cli.common import context_from_args, emit, global_parent, read_input
from bricksmith.errors import EXIT_OK, EXIT_VALIDATION, UsageError
from bricksmith.ops.backup import (
    SdkWorkspaceSource,
    build_config,
    load_backup_settings,
    normalize_extension,
    plan_backup,
    run_backup,
)
from bricksmith.ops.budgets import explain_plan, load_ops_config
from bricksmith.ops.calibrate import CPU_HEAVY, CPU_LIGHT, DRIFT_RATIO, propose
from bricksmith.ops.readiness import InputSpec, TableInspector, evaluate_readiness
from bricksmith.ops.report import build_ops_report, diagnose, render_ops_report
from bricksmith.ops.runlog import DEFAULT_PATH, read_runs
from bricksmith.ops.runs import diagnose_run
from bricksmith.ops.watch_cli import register as register_watch
from bricksmith.runner.report import RunReport
from bricksmith.runner.schedule import HISTORY_RUNS
from bricksmith.runner.service import add_selection_options, plan_from_args, read_plan

if TYPE_CHECKING:
    import argparse

    from bricksmith.plan.model import Plan


def default_inspector(args: argparse.Namespace) -> TableInspector:
    """Build the Spark/Delta inspector for the explicit context (replaced by fakes in tests)."""
    from bricksmith.clients import Clients  # noqa: PLC0415 - heavy integration, loaded where used
    from bricksmith.ops.inspect_spark import SparkDeltaInspector  # noqa: PLC0415

    return SparkDeltaInspector(Clients(context_from_args(args)).spark())


def _load(args: argparse.Namespace) -> tuple[RunReport, Plan | None]:
    report = RunReport.from_json(Path(args.report_in).read_text(encoding="utf-8"))
    return report, read_plan(args.plan) if args.plan else None


def _names(args: argparse.Namespace) -> dict[str, Any]:
    return {"plan_file": args.plan or "plan.json", "report_file": args.report_in}


def _report(args: argparse.Namespace) -> int:
    report, plan = _load(args)
    data = build_ops_report(report, plan, **_names(args))
    emit(args, data, render_ops_report(data))
    return EXIT_OK


def default_workspace(args: argparse.Namespace) -> Any:  # noqa: ANN401 - a WorkspaceClient (replaced by fakes in tests)
    """Build the workspace client for the explicit context (never a fallback profile)."""
    from bricksmith.clients import Clients  # noqa: PLC0415 - heavy integration, loaded where used

    return Clients(context_from_args(args)).workspace()


def default_volume_client(args: argparse.Namespace) -> Any:  # noqa: ANN401 - a volume client (replaced by fakes in tests)
    """Build the Files API volume client for the explicit context."""
    from bricksmith.clients import Clients  # noqa: PLC0415 - heavy integration, loaded where used
    from bricksmith.io.volumes import files_api_client  # noqa: PLC0415

    return files_api_client(Clients(context_from_args(args)))


def _backup_code(args: argparse.Namespace) -> int:
    overrides: dict[str, object] = {
        "folders": tuple(args.folder),
        "volume": args.volume,
        "prefix": args.prefix,
        "extensions": frozenset(normalize_extension(ext) for ext in args.extension),
        "max_file_bytes": args.max_file_bytes,
        "include_git_folders": True if args.include_git_folders else None,
    }
    config = build_config(load_backup_settings(args.project), overrides)
    if context_from_args(args).profile is None:
        msg = "backup-code reads the workspace: pass --profile or select an environment that sets one"
        raise UsageError(msg)
    source = SdkWorkspaceSource(default_workspace(args))
    if args.apply:
        report = run_backup(source, default_volume_client(args), config, date=args.date)
    else:
        report = plan_backup(source, config, date=args.date)
    emit(args, report.to_dict(), report.to_text())
    return EXIT_OK


def _diagnose_run(args: argparse.Namespace) -> int:
    if args.report_in or args.plan or args.task:
        msg = "--run-id reads the run from the workspace: drop --report-in, --plan and --task"
        raise UsageError(msg)
    if context_from_args(args).profile is None:
        msg = "--run-id needs an explicit Databricks profile: pass --profile or select an environment that sets one"
        raise UsageError(msg)
    result = diagnose_run(default_workspace(args), args.run_id)
    emit(args, result.to_dict(), result.to_text())
    return EXIT_OK if result.state != "failed" or result.tasks else EXIT_VALIDATION


def _diagnose(args: argparse.Namespace) -> int:
    if args.run_id is not None:
        return _diagnose_run(args)
    if not args.report_in or not args.task:
        msg = "pass --run-id N, or --report-in with --task"
        raise UsageError(msg)
    report, plan = _load(args)
    try:
        result = diagnose(report, args.task, plan, **_names(args))
    except KeyError as error:
        raise UsageError(error.args[0]) from None
    emit(args, result.to_dict(), result.to_text())
    return EXIT_OK


def _readiness(args: argparse.Namespace) -> int:
    specs = list(load_ops_config(args.project).inputs)
    specs.extend(InputSpec(t, args.max_age, args.min_rows, tuple(args.require_column)) for t in args.table)
    if not specs:
        msg = "nothing to check: pass --table or declare [[ops.inputs]] in bricksmith.toml"
        raise UsageError(msg)
    result = evaluate_readiness(specs, default_inspector(args), datetime.now(UTC))
    emit(args, result.to_dict(), result.to_text())
    return EXIT_OK if result.ready else EXIT_VALIDATION


def _explain(args: argparse.Namespace) -> int:
    plan, _ = plan_from_args(args)
    config = load_ops_config(args.project)
    concurrency = args.concurrency or context_from_args(args).concurrency
    explanation = explain_plan(plan, config, concurrency=concurrency)
    emit(args, explanation.to_dict(), explanation.to_text())
    return EXIT_OK if explanation.ok and not plan.errors else EXIT_VALIDATION


def _calibrate(args: argparse.Namespace) -> int:
    log = read_input(args.log, read_runs)
    plan = read_input(args.plan, read_plan) if args.plan else None
    result = propose(
        log, plan, runs=args.runs, drift_ratio=args.drift_ratio, cpu_heavy=args.cpu_heavy, cpu_light=args.cpu_light
    )
    emit(args, result.to_dict(), result.to_text())
    return EXIT_OK


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Register ``ops report|diagnose|readiness|explain|calibrate|backup-code``."""
    group = subparsers.add_parser(
        "ops", help="run reports, diagnosis, readiness and budgets", parents=[global_parent()]
    )
    commands = group.add_subparsers(dest="command", required=True)

    def with_report(name: str, help_text: str, *, required: bool = True) -> argparse.ArgumentParser:
        parser = commands.add_parser(name, help=help_text, parents=[global_parent()])
        parser.add_argument("--report-in", required=required, help="run report JSON written by `run apply --report`")
        parser.add_argument("--plan", help="the plan of the run (adds dependency context and replay hints)")
        return parser

    with_report("report", "render a run report with diagnoses, recovery and usage").set_defaults(handler=_report)
    diag = with_report(
        "diagnose", "explain one failed task of a run report, or a failed Databricks job run", required=False
    )
    diag.add_argument("--task", help="task id to diagnose (with --report-in)")
    diag.add_argument("--run-id", type=int, help="Databricks job run or task run id: read it from the workspace")
    diag.set_defaults(handler=_diagnose)

    ready = commands.add_parser(
        "readiness", help="evaluate input freshness and completeness", parents=[global_parent()]
    )
    ready.add_argument("--project", default=".", help="project root holding bricksmith.toml (default: .)")
    ready.add_argument("--table", action="append", default=[], help="physical table to check (repeatable)")
    ready.add_argument("--max-age", type=float, help="maximum age in seconds for --table inputs")
    ready.add_argument("--min-rows", type=int, help="minimum row count for --table inputs")
    ready.add_argument("--require-column", action="append", default=[], help="column that must exist")
    ready.set_defaults(handler=_readiness)

    register_watch(commands)

    explain = commands.add_parser(
        "explain", help="dry-run: expensive operations and budget violations", parents=[global_parent()]
    )
    add_selection_options(explain)
    explain.add_argument("--concurrency", type=int, help="requested parallel tasks (default: the context's)")
    explain.set_defaults(handler=_explain)

    calibrate = commands.add_parser(
        "calibrate",
        help="propose a profile and weight per task from past metrics (read-only; applies nothing)",
        parents=[global_parent()],
    )
    calibrate.add_argument("--log", default=str(DEFAULT_PATH), help="run log JSON Lines store (default: the project's)")
    calibrate.add_argument("--plan", help="a plan file: shows each task's declared weight beside the proposal")
    calibrate.add_argument("--runs", type=int, default=HISTORY_RUNS, help="newest runs to read (default: %(default)s)")
    calibrate.add_argument("--drift-ratio", type=float, default=DRIFT_RATIO, help="flag a duration change beyond this")
    calibrate.add_argument("--cpu-heavy", type=float, default=CPU_HEAVY, help="median CPU seconds from which: heavy")
    calibrate.add_argument("--cpu-light", type=float, default=CPU_LIGHT, help="median CPU seconds below which: light")
    calibrate.set_defaults(handler=_calibrate)

    backup = commands.add_parser(
        "backup-code",
        help="archive workspace code folders to a volume (preview by default; --apply writes)",
        parents=[global_parent()],
    )
    backup.add_argument("--project", default=".", help="project root holding bricksmith.toml (default: .)")
    backup.add_argument("--folder", action="append", default=[], help="workspace folder to back up (repeatable)")
    backup.add_argument("--volume", help="target volume catalog.schema.volume")
    backup.add_argument("--prefix", help="path inside the volume before the date folder")
    backup.add_argument(
        "--extension", action="append", default=[], help="allowed file extension (repeatable; replaces the default)"
    )
    backup.add_argument("--max-file-bytes", type=int, help="skip files larger than this many bytes")
    backup.add_argument("--include-git-folders", action="store_true", help="also back up Databricks Git folders")
    backup.add_argument("--date", help="date folder YYYY-MM-DD (default: today in UTC)")
    backup.add_argument("--apply", action="store_true", help="write the archives (default: preview only)")
    backup.set_defaults(handler=_backup_code)
