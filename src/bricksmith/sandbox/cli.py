"""The ``sandbox`` command group: ``sandbox sweep`` previews by default and drops only with ``--apply``."""

from __future__ import annotations

import datetime as dt
from typing import TYPE_CHECKING

from bricksmith.cli.common import context_from_args, emit, global_parent
from bricksmith.errors import EXIT_OK, EXIT_RUN_FAILED

if TYPE_CHECKING:
    import argparse

    from bricksmith.context import ExecutionContext
    from bricksmith.sandbox.sweep import CatalogLister, SweepReport


def _lister(execution: ExecutionContext) -> CatalogLister:
    """Return the workspace-backed lister; the SDK loads only here."""
    from bricksmith.clients import Clients  # noqa: PLC0415 - heavy integration, loaded where used
    from bricksmith.sandbox.sweep import WorkspaceLister  # noqa: PLC0415

    return WorkspaceLister(Clients(execution).workspace())


def _text(report: SweepReport) -> str:
    verb = "dropped" if report.applied else "would drop"
    lines = [f"sandbox target {report.target} ({report.today.isoformat()}): {', '.join(report.schemas) or 'no schema'}"]
    lines += [f"  absent schema {name}" for name in report.absent]
    for decision in report.decisions:
        mark = verb if decision.action == "drop" else "keep"
        lines.append(f"  {mark:<10} {decision.full_name} ({decision.kind}): {decision.reason}")
    lines += [f"  FAILED     {name}: {error}" for name, error in report.failed]
    if not report.applied and report.candidates:
        lines.append(f"preview only: rerun with --apply to drop {len(report.candidates)} object(s)")
    return "\n".join(lines)


def _sweep(args: argparse.Namespace) -> int:
    from bricksmith.sandbox.sweep import sweep  # noqa: PLC0415 - keeps the parser light

    execution = context_from_args(args)
    today = dt.date.fromisoformat(args.today) if args.today else None
    report = sweep(args.project, execution, _lister(execution), apply=args.apply, today=today)
    emit(args, report.to_dict(), _text(report))
    return EXIT_RUN_FAILED if report.failed else EXIT_OK


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Register ``sandbox sweep``."""
    group = subparsers.add_parser("sandbox", help="developer sandbox owner tags and sweep", parents=[global_parent()])
    commands = group.add_subparsers(dest="command", required=True)
    sweep = commands.add_parser(
        "sweep",
        help="list the sandbox target's expired or stale untagged tables and views; drop them only with --apply",
        parents=[global_parent()],
    )
    sweep.add_argument("--project", default=".", help="project root holding bricksmith.toml (default: .)")
    sweep.add_argument("--apply", action="store_true", help="drop the candidates (default: preview, change nothing)")
    sweep.add_argument("--today", help="ISO date the expiry and age are judged against (default: today, UTC)")
    sweep.set_defaults(handler=_sweep)
