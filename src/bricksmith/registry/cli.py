"""The ``registry`` command group."""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import TYPE_CHECKING, Any

from bricksmith.cli.common import emit, global_parent
from bricksmith.errors import EXIT_OK, EXIT_VALIDATION, ConfigError
from bricksmith.registry.checks import load_baseline, run_check, write_baseline
from bricksmith.registry.debt import (
    ceilings_ref,
    collect_debt,
    load_ceilings,
    lowered_ceilings,
    over_ceiling,
    per_rule,
    raised_ceilings,
    write_ceilings,
)
from bricksmith.registry.model import load_registry
from bricksmith.registry.preset import default_preset, is_builtin, load_preset
from bricksmith.registry.provenance import coverage
from bricksmith.registry.suggest import DEFAULT_LIMIT, DEFAULT_MIN_SCORE, suggest

if TYPE_CHECKING:
    import argparse

    from bricksmith.graph.model import TaskGraph


def _graph(project: str, today: dt.date | None) -> TaskGraph:
    """Load the task graph of ``project`` offline (tasks are parsed, never imported or run)."""
    from bricksmith.graph.build import load_graph  # noqa: PLC0415 - discovery only when a project is checked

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


def _debt_text(report: dict[str, Any]) -> str:
    lines = [f"{'rule':34} {'count':>5} {'ceiling':>7} {'oldest':>7} {'expires':10} expired"]
    for row in report["rules"]:
        oldest = "unknown" if row["oldest_age_days"] is None else f"{row['oldest_age_days']}d"
        ceiling = "-" if row["ceiling"] is None else row["ceiling"]
        expiry = row["nearest_expiry"] or "-"
        lines.append(f"{row['rule']:34} {row['count']:>5} {ceiling:>7} {oldest:>7} {expiry:10} {row['expired']}")
    lines.extend(f"over ceiling: {rule}" for rule in report["over_ceiling"])
    lines.extend(f"ceiling raised against {report['against']}: {rule}" for rule in report["raised"])
    lines.extend(f"refused to raise the ceiling of {rule}" for rule in report["refused"])
    lines.append(
        f"{'OK' if report['ok'] else 'FAILED'}: {len(report['entries'])} exemptions in {len(report['rules'])} rules"
    )
    if not report["ceilings_file"]:
        lines.append("no ceilings file: run with --write-ceilings to start the ratchet")
    return "\n".join(lines)


def _debt(args: argparse.Namespace) -> int:
    registry = load_registry(args.registry)
    preset = load_preset(args.preset) if is_builtin(args.preset) or Path(args.preset).exists() else default_preset()
    today = dt.date.fromisoformat(args.today) if args.today else None
    entries = collect_debt(registry, preset, load_baseline(args.baseline), today)
    exists = Path(args.ceilings).exists()
    ceilings = load_ceilings(args.ceilings)
    refused: tuple[str, ...] = ()
    if args.write_ceilings:
        written, refused = lowered_ceilings(per_rule(entries), ceilings if exists else None)
        if not refused:
            write_ceilings(args.ceilings, written)
            ceilings, exists = written, True
    committed = ceilings_ref(args.against, args.ceilings, args.repo) if args.against else None
    if committed is not None and not exists:
        # A deleted file lifts every ceiling the ref holds, an empty file (ceiling 0 everywhere) included.
        rows = per_rule(entries, committed)
        over, raised = over_ceiling(rows, committed), tuple(sorted(committed))
    else:
        rows = per_rule(entries, ceilings)
        over = over_ceiling(rows, ceilings) if exists else ()
        raised = raised_ceilings(ceilings, committed or {}) if args.against else ()
    report: dict[str, Any] = {
        "ok": not (over or raised or refused),
        "ceilings_file": exists,
        "against": args.against,
        "over_ceiling": list(over),
        "raised": list(raised),
        "refused": list(refused),
        "rules": [row.to_dict() for row in rows],
        "entries": [entry.to_dict() for entry in entries],
    }
    emit(args, report, _debt_text(report))
    return EXIT_OK if report["ok"] else EXIT_VALIDATION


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
    """Register ``registry check``, ``debt``, ``provenance`` and ``suggest``; offline, no Spark."""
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
    debt = commands.add_parser(
        "debt",
        help="report exemptions by rule, age and expiry and enforce decreasing ceilings",
        parents=[global_parent()],
    )
    debt.add_argument("--registry", default="registry/columns.toml", help="registry TOML file")
    debt.add_argument(
        "--preset", default="registry/naming.toml", help="preset TOML file, or builtin:<name> (defaults if absent)"
    )
    debt.add_argument("--baseline", default="registry/baseline.json", help="ratchet baseline file")
    debt.add_argument("--ceilings", default="registry/ceilings.json", help="per-rule ceilings file")
    debt.add_argument("--write-ceilings", action="store_true", help="record current counts, lowering ceilings only")
    debt.add_argument("--against", metavar="REF", help="fail when a ceiling is above the one at this git ref")
    debt.add_argument("--repo", default=".", help="repository root used to read the ceilings at --against")
    debt.add_argument("--today", help="ISO date used for age and expiry (default: today, UTC)")
    debt.set_defaults(handler=_debt)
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
