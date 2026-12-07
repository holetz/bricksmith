"""The ``ci`` command group."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

from bricksmith.ci.doctor import (
    DEFAULT_API_URL,
    DEFAULT_CHECKS,
    ENFORCED,
    NOT_ENFORCED,
    NOT_VERIFIED,
    GateReport,
    GitHubProvider,
    check_gate,
    check_repo_name,
    repo_from_remote,
)
from bricksmith.cli.common import emit, global_parent
from bricksmith.errors import EXIT_CONFIG, EXIT_OK, EXIT_VALIDATION

if TYPE_CHECKING:
    import argparse


def _token() -> str | None:
    return os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or None


def _doctor(args: argparse.Namespace) -> int:
    expected = tuple(args.check or DEFAULT_CHECKS)
    repo = check_repo_name(args.repo) if args.repo else repo_from_remote(args.project)
    if repo is None:
        report = GateReport(
            NOT_VERIFIED,
            "",
            args.branch or "",
            expected,
            (),
            expected,
            "origin is not a github.com remote; pass --repo",
        )
    else:
        report = check_gate(GitHubProvider(args.api_url, _token()), repo, args.branch, expected)
    emit(args, report.to_dict(), report.to_text())
    return {ENFORCED: EXIT_OK, NOT_ENFORCED: EXIT_VALIDATION, NOT_VERIFIED: EXIT_CONFIG}[report.verdict]


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Register ``ci doctor``, which reads branch rules from the hosting provider and changes nothing."""
    group = subparsers.add_parser("ci", help="continuous integration checks", parents=[global_parent()])
    commands = group.add_subparsers(dest="command", required=True)
    doctor = commands.add_parser(
        "doctor", help="check that the provider requires the gate's checks on the branch", parents=[global_parent()]
    )
    doctor.add_argument("--project", default=".", help="project root whose origin names the repository (default: .)")
    doctor.add_argument("--repo", help="owner/name on GitHub (default: parsed from origin)")
    doctor.add_argument("--branch", help="protected branch (default: the repository's default branch)")
    doctor.add_argument(
        "--check", action="append", help=f"check name that must be required; repeatable (default: {DEFAULT_CHECKS[0]})"
    )
    doctor.add_argument("--api-url", default=DEFAULT_API_URL, help="GitHub API base, https only (default: github.com)")
    doctor.set_defaults(handler=_doctor)
