"""Run the Databricks CLI for ``bundle plan`` and keep a saved plan on disk.

:func:`run_cli` is the only place a child process starts; tests replace it. Nothing here reads or prints
resource state: callers get the parsed plan document and render keys and actions only.
"""

from __future__ import annotations

import json
import os
import subprocess
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final

from bricksmith.env import auth_settings
from bricksmith.errors import ConfigError, ValidationError

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

    from bricksmith.context import ExecutionContext

CLI: Final = "databricks"
SAVED_VERSION: Final = 1


@dataclass(frozen=True)
class CliResult:
    """What the Databricks CLI returned."""

    returncode: int
    stdout: str
    stderr: str


def run_cli(args: Sequence[str], cwd: Path, env: Mapping[str, str]) -> CliResult:
    """Run ``databricks <args>`` in ``cwd``; a missing executable is a configuration error."""
    try:
        done = subprocess.run(  # noqa: S603 - fixed executable, argument list, no shell
            [CLI, *args], cwd=cwd, env=dict(env), capture_output=True, text=True, check=False
        )
    except FileNotFoundError:
        msg = f"the Databricks CLI ({CLI}) is not installed or not on PATH"
        raise ConfigError(msg) from None
    return CliResult(done.returncode, done.stdout, done.stderr)


def child_environment(context: ExecutionContext) -> dict[str, str]:
    """Return the process environment plus the explicit context's unified-auth settings."""
    return {**os.environ, **auth_settings(context)}


def scope_flags(context: ExecutionContext, target: str | None) -> list[str]:
    """``-t``/``-p`` for the selected target and profile; nothing falls back to ``DEFAULT``."""
    flags: list[str] = []
    if target:
        flags += ["-t", target]
    if context.profile:
        flags += ["-p", context.profile]
    return flags


def fetch_plan(project: Path, context: ExecutionContext, target: str | None) -> dict[str, Any]:
    """Run ``bundle plan -o json`` and return its JSON object."""
    args = ["bundle", "plan", "-o", "json", *scope_flags(context, target)]
    result = run_cli(args, project, child_environment(context))
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip().splitlines()
        msg = f"`databricks bundle plan` failed (exit {result.returncode}): {detail[-1] if detail else 'no output'}"
        raise ConfigError(msg)
    try:
        document = json.loads(result.stdout)
    except json.JSONDecodeError:
        msg = "`databricks bundle plan -o json` did not print JSON; use a Databricks CLI that supports it"
        raise ValidationError(msg) from None
    if not isinstance(document, dict):
        msg = "unexpected bundle plan shape: expected a JSON object"
        raise ValidationError(msg)
    return document


def save_plan(path: Path, document: dict[str, Any], *, project: Path, target: str | None, profile: str | None) -> None:
    """Write the plan with its scope; the file holds workspace paths, so it is owner-only (0600)."""
    saved = {
        "bricksmith_plan": SAVED_VERSION,
        "plan": document,
        "profile": profile,
        "project": str(project),
        "target": target,
    }
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        handle.write(json.dumps(saved, indent=2, sort_keys=True) + "\n")
    path.chmod(0o600)
