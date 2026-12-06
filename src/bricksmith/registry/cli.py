"""The ``registry`` command group."""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import TYPE_CHECKING

from bricksmith.cli.common import emit, global_parent
from bricksmith.errors import EXIT_OK, EXIT_VALIDATION, ConfigError
from bricksmith.registry.checks import load_baseline, run_check, write_baseline
from bricksmith.registry.model import load_registry
from bricksmith.registry.preset import default_preset, is_builtin, load_preset
from bricksmith.registry.provenance import coverage
from bricksmith.registry.suggest import DEFAULT_LIMIT, DEFAULT_MIN_SCORE, suggest

if TYPE_CHECKING:
    import argparse

    from bricksmith.graph.model import TaskGraph


def _graph(project: str, today: dt.date | None) -> TaskGraph:
    """Load the task graph of ``project`` offline (tasks are parsed, never imported or run)."""
    from bricksmith.graph import load_graph  # noqa: PLC0415 - discovery only when a project is checked

    config = Path(project) / "bricksmith.toml"
    if not config.is_file():
        msg = f"{config} not found: --project must be a project root holding bricksmith.toml"
        raise ConfigError(msg)
    return load_graph(project, today=today)


def _check(args: argparse.Namespace) -> int:
    registry = load_registry(args.registry)
    preset = load_preset(args.preset) if is_builtin(args.preset) or Path(args.preset).exists() else default_preset()
    today = dt.date.fromisoformat(args.today) if args.today else None
    graph = _graph(args.project, today) if args.project else None
    baseline = load_baseline(args.baseline)
    report = run_check(registry, preset, baseline, today, graph, root=Path(args.repo))
    if args.write_baseline:
        write_baseline(args.baseline, report)
        report = run_check(registry, preset, load_baseline(args.baseline), today, graph, root=Path(args.repo))
    emit(args, report.to_dict(), report.to_text())
    return EXIT_OK if report.ok else EXIT_VALIDATION


def _provenance(args: argparse.Namespace) -> int:
    report = coverage(load_registry(args.registry), Path(args.repo))
    emit(args, report.to_dict(), report.to_text())
    return EXIT_OK


def _suggest(args: argparse.Namespace) -> int:
    result = suggest(
        load_registry(args.registry), args.name, args.description, limit=args.limit, min_score=args.min_score
    )
    emit(args, result.to_dict(), result.to_text())
    return EXIT_OK


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Register ``registry check``, ``registry provenance`` and ``registry suggest``; offline, no Spark."""
    group = subparsers.add_parser("registry", help="column registry and naming checks", parents=[global_parent()])
    commands = group.add_subparsers(dest="command", required=True)
    check = commands.add_parser("check", help="check the registry offline", parents=[global_parent()])
    check.add_argument("--registry", default="registry/columns.toml", help="registry TOML file")
    check.add_argument(
        "--preset", default="registry/naming.toml", help="preset TOML file, or builtin:<name> (defaults if absent)"
    )
    check.add_argument("--project", help="also check the task graph of this project root (holding bricksmith.toml)")
    check.add_argument("--baseline", default="registry/baseline.json", help="ratchet baseline file")
    check.add_argument("--write-baseline", action="store_true", help="tolerate all current errors")
    check.add_argument("--repo", default=".", help="repository root that the verified_against stamps cite")
    check.add_argument("--today", help="ISO date used for exception expiry (default: today, UTC)")
    check.set_defaults(handler=_check)
    provenance = commands.add_parser(
        "provenance", help="report which descriptions are reviewed and verified", parents=[global_parent()]
    )
    provenance.add_argument("--registry", default="registry/columns.toml", help="registry TOML file")
    provenance.add_argument("--repo", default=".", help="repository root that the verified_against stamps cite")
    provenance.set_defaults(handler=_provenance)
    suggest_command = commands.add_parser(
        "suggest", help="find existing registry equivalents before adding a name", parents=[global_parent()]
    )
    suggest_command.add_argument("--registry", default="registry/columns.toml", help="registry TOML file")
    suggest_command.add_argument("--name", required=True, help="the proposed column or table name")
    suggest_command.add_argument("--description", default="", help="what the proposed name means")
    suggest_command.add_argument("--limit", type=int, default=DEFAULT_LIMIT, help="most candidates to list")
    suggest_command.add_argument(
        "--min-score", type=float, default=DEFAULT_MIN_SCORE, help="best score at or above which the decision is reuse"
    )
    suggest_command.set_defaults(handler=_suggest)
