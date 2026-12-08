"""The ``agents`` command group: ``agents lint`` checks router skills against the registered CLI."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from bricksmith.agentpack.lint import lint_pack, shipped_pack
from bricksmith.cli.common import emit, global_parent
from bricksmith.errors import UsageError

if TYPE_CHECKING:
    import argparse


def _lint(args: argparse.Namespace) -> int:
    root = Path(args.path) if args.path else shipped_pack()
    if not root.is_dir():
        message = f"not a directory: {root}"
        raise UsageError(message)
    report = lint_pack(root)
    emit(args, report.to_dict(), report.to_text())
    return report.exit_code


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Register ``agents lint``; it reads skill files only and runs none of their commands."""
    group = subparsers.add_parser("agents", help="agent skills over the public CLI", parents=[global_parent()])
    commands = group.add_subparsers(dest="command", required=True)
    lint = commands.add_parser(
        "lint",
        help="check router skills: one registered command with --json per step, done is an exit code; exit 4 on "
        "findings",
        parents=[global_parent()],
    )
    lint.set_defaults(handler=_lint)
    lint.add_argument("path", nargs="?", help="a pack directory or one skill directory (default: the shipped pack)")
