"""The ``doctor`` command: offline prerequisite checks that diagnose and instruct, never install."""

from __future__ import annotations

from typing import TYPE_CHECKING

from bricksmith.cli.common import emit, global_parent
from bricksmith.doctor import run_doctor
from bricksmith.errors import EXIT_CONFIG, EXIT_OK

if TYPE_CHECKING:
    import argparse


def _doctor(args: argparse.Namespace) -> int:
    report = run_doctor(args.project, profile=args.profile, env_file=args.env_file)
    emit(args, report.to_dict(), report.to_text())
    return EXIT_CONFIG if report.failed else EXIT_OK


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Register ``doctor``."""
    doctor = subparsers.add_parser(
        "doctor", help="check the project's prerequisites; never installs anything", parents=[global_parent()]
    )
    doctor.add_argument("--project", default=".", help="project root to check (default: the current directory)")
    doctor.set_defaults(handler=_doctor)
