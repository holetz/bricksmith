"""Run the Databricks CLI for ``bundle plan`` and keep a saved plan on disk.

:func:`run_cli` is the only place a child process starts; tests replace it. Nothing here reads or prints
resource state: callers get the parsed plan document and render keys and actions only.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

from bricksmith.env import auth_settings
from bricksmith.errors import BricksmithError, ConfigError, ValidationError

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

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


def _json_call(args: list[str], context: ExecutionContext) -> object:
    """Run a read-only ``databricks`` command with ``-o json`` under the context's profile and parse its output."""
    profile = ["-p", context.profile] if context.profile else []
    result = run_cli([*args, "-o", "json", *profile], Path.cwd(), child_environment(context))
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip().splitlines()
        msg = (
            f"`databricks {' '.join(args)}` failed (exit {result.returncode}): {detail[-1] if detail else 'no output'}"
        )
        raise ConfigError(msg)
    try:
        return json.loads(result.stdout or "null")
    except json.JSONDecodeError:
        msg = f"`databricks {' '.join(args)} -o json` did not print JSON"
        raise ValidationError(msg) from None


def _job_entries(document: object) -> list[tuple[str, int, str]]:
    """Return ``(name, id, creator)`` of every job a ``jobs list`` document carries."""
    entries = document if isinstance(document, list) else []
    found: list[tuple[str, int, str]] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        settings = entry.get("settings")
        name = settings.get("name") if isinstance(settings, dict) else None
        job_id = entry.get("job_id")
        if isinstance(name, str) and isinstance(job_id, int):
            found.append((name, job_id, str(entry.get("creator_user_name") or "")))
    return found


def resolve_jobs(wanted: Mapping[str, str], context: ExecutionContext) -> dict[str, int]:
    """Resolve job names to the ids deployed in the context's workspace, at deploy time.

    ``wanted`` maps each job name to the deployment unit that deploys it, named when the job is missing. A
    copy a development-mode target deployed for the current user (``[dev <user>] <name>``) wins over the
    exact name; no match, or more than one, is a validation error, never a guess.
    """
    if not wanted:
        return {}
    jobs = _job_entries(_json_call(["jobs", "list"], context))
    me_document = _json_call(["current-user", "me"], context)
    me = me_document.get("userName") if isinstance(me_document, dict) else None
    resolved: dict[str, int] = {}
    for name, unit in sorted(wanted.items()):
        mine = [i for n, i, creator in jobs if creator == me and re.fullmatch(rf"\[dev [^\]]+\] {re.escape(name)}", n)]
        exact = [i for n, i, _ in jobs if n == name]
        matches = mine or exact
        if not matches:
            msg = f"job {name!r} is not deployed in this workspace; deploy unit {unit} first (see `bundle units`)"
            raise ValidationError(msg)
        if len(matches) > 1:
            msg = f"{len(matches)} jobs are named {name!r}; give the job a unique name so it resolves by name"
            raise ValidationError(msg)
        resolved[name] = matches[0]
    return resolved


def fetch_plan(
    project: Path, context: ExecutionContext, target: str | None, extra_env: Mapping[str, str] | None = None
) -> dict[str, Any]:
    """Run ``bundle plan -o json`` and return its JSON object; ``extra_env`` reaches the resource loader."""
    args = ["bundle", "plan", "-o", "json", *scope_flags(context, target)]
    result = run_cli(args, project, {**child_environment(context), **(extra_env or {})})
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


def save_plan(  # noqa: PLR0913 - the saved scope is keyword-only
    path: Path,
    document: dict[str, Any],
    *,
    project: Path,
    target: str | None,
    profile: str | None,
    revision: str | None = None,
    unit: str | None = None,
) -> None:
    """Write the plan with its scope (deployment unit included) and git revision; the file is owner-only (0600)."""
    saved = {
        "bricksmith_plan": SAVED_VERSION,
        "plan": document,
        "profile": profile,
        "project": str(project),
        "revision": revision,
        "target": target,
        "unit": unit,
    }
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        handle.write(json.dumps(saved, indent=2, sort_keys=True) + "\n")
    path.chmod(0o600)


@dataclass(frozen=True)
class SavedPlan:
    """A plan file written by :func:`save_plan`."""

    document: dict[str, Any]
    project: str
    target: str | None
    profile: str | None
    revision: str | None = None
    unit: str | None = None


def load_plan(path: Path) -> SavedPlan:
    """Read a saved plan file; anything that is not one is a validation error."""
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        msg = f"cannot read a saved bundle plan from {path}"
        raise ValidationError(msg) from None
    if (
        not isinstance(saved, dict)
        or saved.get("bricksmith_plan") != SAVED_VERSION
        or not isinstance(saved.get("plan"), dict)
    ):
        msg = f"{path} is not a bricksmith bundle plan (save one with `bricksmith bundle plan --save`)"
        raise ValidationError(msg)
    revision, unit = saved.get("revision"), saved.get("unit")
    return SavedPlan(
        saved["plan"],
        str(saved.get("project") or "."),
        saved.get("target"),
        saved.get("profile"),
        revision if isinstance(revision, str) and revision else None,
        unit if isinstance(unit, str) and unit else None,
    )


def deploy_plan(  # noqa: PLR0913 - the approval and the loader environment are keyword-only
    document: dict[str, Any],
    project: Path,
    context: ExecutionContext,
    target: str | None,
    *,
    auto_approve: bool,
    extra_env: Mapping[str, str] | None = None,
) -> str:
    """Run ``bundle deploy --plan`` on exactly the reviewed plan and return the CLI's output."""
    with tempfile.TemporaryDirectory() as folder:
        reviewed = Path(folder) / "plan.json"
        descriptor = os.open(reviewed, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(document, handle)
        args = ["bundle", "deploy", "--plan", str(reviewed), *scope_flags(context, target)]
        if auto_approve:
            args.append("--auto-approve")
        result = run_cli(args, project, {**child_environment(context), **(extra_env or {})})
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip().splitlines()
        last = detail[-1] if detail else "no output"
        msg = f"`databricks bundle deploy --plan` failed (exit {result.returncode}): {last}"
        raise BricksmithError(msg)
    return result.stdout
