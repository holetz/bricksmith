"""The ``agents`` command group: ``agents lint`` checks router skills; ``agents install`` writes them per harness."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from bricksmith.agentpack.install import HARNESSES, apply_install, plan_install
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


def _install(args: argparse.Namespace) -> int:
    project = Path(args.project)
    if not project.is_dir():
        message = f"not a directory: {project}"
        raise UsageError(message)
    plan = plan_install(project, args.harness, mcp=not args.no_mcp, env=args.mcp_env, warehouse=args.mcp_warehouse)
    if args.apply:
        plan = apply_install(plan)
    emit(args, plan.to_dict(), plan.to_text())
    return plan.exit_code


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Register ``agents lint`` (reads skill files only) and ``agents install`` (writes only with --apply)."""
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
    install = commands.add_parser(
        "install",
        help="write the shipped skills and the MCP registration for each harness; preview unless --apply; exit 4 on "
        "a conflict, nothing written",
        parents=[global_parent()],
    )
    install.set_defaults(handler=_install)
    install.add_argument("--project", default=".", help="project root to install into (default: .)")
    install.add_argument(
        "--harness",
        action="append",
        choices=sorted(HARNESSES),
        help="harness to install for; repeat for several (default: all)",
    )
    install.add_argument("--no-mcp", action="store_true", help="write the skills only, no MCP registration")
    install.add_argument("--mcp-env", help="environment the registered server activates (--env of bricksmith-mcp)")
    install.add_argument("--mcp-warehouse", help="SQL warehouse id the registered server uses (--warehouse)")
    install.add_argument("--apply", action="store_true", help="write the files; without it nothing is written")
