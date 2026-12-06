"""The ``hygiene`` command group."""

from __future__ import annotations

import dataclasses
from pathlib import Path
from typing import TYPE_CHECKING

from bricksmith.cli.common import emit, global_parent
from bricksmith.errors import EXIT_OK, EXIT_VALIDATION, ConfigError
from bricksmith.hygiene.checks import check_repository, load_config

if TYPE_CHECKING:
    import argparse


def _check(args: argparse.Namespace) -> int:
    project = Path(args.project)
    config = load_config(project)
    if args.max_file_bytes is not None:
        if args.max_file_bytes <= 0:
            msg = "--max-file-bytes must be a positive integer"
            raise ConfigError(msg)
        config = dataclasses.replace(config, max_file_bytes=args.max_file_bytes)
    if args.folder:
        config = dataclasses.replace(config, folders=tuple(args.folder))
    report = check_repository(project, config)
    emit(args, report.to_dict(), report.to_text())
    return EXIT_OK if report.ok else EXIT_VALIDATION


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Register ``hygiene check``, which reads the git index offline."""
    group = subparsers.add_parser("hygiene", help="repository hygiene checks", parents=[global_parent()])
    commands = group.add_subparsers(dest="command", required=True)
    check = commands.add_parser(
        "check", help="check the tracked files of a project repository", parents=[global_parent()]
    )
    check.add_argument("--project", default=".", help="project root, a git work tree (default: .)")
    check.add_argument("--max-file-bytes", type=int, help="size cap per tracked file (overrides [hygiene])")
    check.add_argument(
        "--folder", action="append", help="declared top-level folder; repeatable (overrides [hygiene] folders)"
    )
    check.set_defaults(handler=_check)
