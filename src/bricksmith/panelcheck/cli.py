"""The ``panel`` command group: ``panel check`` runs every applicable validator and prints one report."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

from bricksmith.cli.common import emit, global_parent
from bricksmith.panelcheck.runner import (
    consumption_checks,
    fidelity_checks,
    numbers_checks,
    report_file_checks,
    run_checks,
)

if TYPE_CHECKING:
    import argparse


def _numbers_source(args: argparse.Namespace) -> Any:  # noqa: ANN401
    """Return the numbers source of the explicit context (replaced by fakes in tests)."""
    from bricksmith.cli.common import context_from_args  # noqa: PLC0415
    from bricksmith.clients import Clients  # noqa: PLC0415
    from bricksmith.quality.numbers import SparkNumbersSource  # noqa: PLC0415

    return SparkNumbersSource(Clients(context_from_args(args)).spark())


def _check(args: argparse.Namespace) -> int:
    project = Path(args.project)
    checks = [
        *consumption_checks(project),
        *fidelity_checks(project, args.sheet),
        *numbers_checks(args.numbers_contract, (lambda: _numbers_source(args)) if args.live else None, project),
        *report_file_checks(
            args.report_file,
            schema=args.schema,
            model=args.model,
            against=args.against,
            key=args.key,
            entity_key=args.entity_key,
            field_key=args.field_key,
            ignore=args.ignore,
        ),
    ]
    report = run_checks(checks, strict=args.strict)
    emit(args, report.to_dict(), report.to_text())
    return report.exit_code


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Register ``panel check``; it reads the project and the named files, and a workspace only with ``--live``."""
    group = subparsers.add_parser("panel", help="panel validators in one report", parents=[global_parent()])
    commands = group.add_subparsers(dest="command", required=True)
    check = commands.add_parser(
        "check", help="run every applicable validator and print one report", parents=[global_parent()]
    )
    check.set_defaults(handler=_check)
    check.add_argument("--project", default=".", help="project root (default: .)")
    check.add_argument("--sheet", help="fidelity sheet (default: fidelity.toml when it exists)")
    check.add_argument("--numbers-contract", help="numbers contract to evaluate (reads a workspace; needs --live)")
    check.add_argument("--live", action="store_true", help="let the numbers check read the explicit workspace context")
    check.add_argument("--report-file", action="append", default=[], help="a finished report file; repeatable")
    check.add_argument("--schema", help="JSON Schema for each report file (needs the report-files extra)")
    check.add_argument("--model", help="JSON model file mapping entities to fields, for the fields validator")
    check.add_argument("--against", help="counterpart file for the parity validator")
    check.add_argument("--key", default="id", help="the key holding a reference (default: id)")
    check.add_argument("--entity-key", default="entity", help="the key naming an entity (default: entity)")
    check.add_argument("--field-key", default="field", help="the key naming a field (default: field)")
    check.add_argument("--ignore", action="append", default=[], help="a key dropped at any depth for parity")
    check.add_argument("--strict", action="store_true", help="exit 3 when any check is not verified")
