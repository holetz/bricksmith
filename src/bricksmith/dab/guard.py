"""The deploy guard: what must hold before a protected target is deployed, and the marker it leaves behind.

```toml
[targets.prod]
protected = true
origins = ["pipeline-principal"]
branch = "main"                      # the branch every deploy to this target comes from
marker = "/Shared/.bricksmith/prod"  # optional workspace file recording the deployed revision
```

Four conditions are checked in order and each refuses with its own reason: a clean working tree, a head level
with the declared branch, a plan saved at the current head, and a head that does not move the marker's revision
backwards. After a successful deploy the marker is rewritten with the new head; ``bundle status`` reads it.
Git and the Databricks CLI are injectable so tests need neither a workspace nor a network.
"""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

from bricksmith.dab import deploy
from bricksmith.errors import AuthorizationError, ConfigError

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    from bricksmith.context import ExecutionContext
    from bricksmith.tasks.project import TargetNames

type GitRunner = Callable[[Sequence[str], Path], tuple[int, str]]
type CliRunner = Callable[[Sequence[str], Path, Mapping[str, str]], deploy.CliResult]

MARKER_ROOT: Final = "/Shared/.bricksmith/deployed"
SHOWN_FILES: Final = 5
_ABSENT: Final = ("does not exist", "doesn't exist", "not found", "resource_does_not_exist")


class DeployGuardError(AuthorizationError):
    """A deploy to a protected target was refused before anything was deployed."""

    code = "deploy_guard_refused"


@dataclass(frozen=True)
class Marker:
    """The revision last deployed to a target, as the remote marker records it."""

    revision: str
    branch: str
    deployed_at: str

    def to_dict(self) -> dict[str, str]:
        """Return the machine-readable form."""
        return {"branch": self.branch, "deployed_at": self.deployed_at, "revision": self.revision}


def run_git(args: Sequence[str], cwd: Path) -> tuple[int, str]:
    """Run ``git <args>`` in ``cwd`` and return the exit code with the combined output."""
    try:
        done = subprocess.run(  # noqa: S603 - fixed executable, argument list, no shell
            ["git", *args],  # noqa: S607 - resolved through PATH like the Databricks CLI
            cwd=cwd,
            capture_output=True,
            text=True,
            check=False,
        )
    except FileNotFoundError:
        return 127, "git is not installed or not on PATH"
    return done.returncode, (done.stdout + done.stderr).rstrip()


def head_revision(project: Path, git: GitRunner | None = None) -> str:
    """Return the commit the project is at; a project outside a git repository is a configuration error."""
    code, out = (git or run_git)(["rev-parse", "HEAD"], project)
    if code != 0 or not out:
        msg = f"cannot read the git head of {project} ({out or 'no output'}); protected targets deploy from a checkout"
        raise ConfigError(msg)
    return out.splitlines()[-1].strip()


def marker_path(project: Path, declared: TargetNames) -> str:
    """Return the workspace path of the target's marker: the declared one, else a per-project default."""
    return declared.marker or f"{MARKER_ROOT}/{project.name}-{declared.name}.json"


def _scope(context: ExecutionContext, target: str | None) -> list[str]:
    return deploy.scope_flags(context, target)


def read_marker(
    project: Path, context: ExecutionContext, declared: TargetNames, cli: CliRunner | None = None
) -> Marker | None:
    """Read the remote marker; ``None`` means nothing was ever recorded, any other failure is an error."""
    run = cli or deploy.run_cli
    path = marker_path(project, declared)
    result = run(
        ["workspace", "export", path, "--format", "AUTO", *_scope(context, None)],
        project,
        deploy.child_environment(context),
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        if any(word in detail.casefold() for word in _ABSENT):
            return None
        msg = f"cannot read the deploy marker {path} ({detail.splitlines()[-1] if detail else 'no output'})"
        raise ConfigError(msg)
    try:
        data: Any = json.loads(result.stdout)
        return Marker(str(data["revision"]), str(data.get("branch", "")), str(data.get("deployed_at", "")))
    except (json.JSONDecodeError, KeyError, TypeError):
        msg = f"the deploy marker {path} is not a bricksmith marker; fix or remove it before deploying"
        raise ConfigError(msg) from None


def write_marker(
    project: Path,
    context: ExecutionContext,
    declared: TargetNames,
    revision: str,
    cli: CliRunner | None = None,
) -> Marker:
    """Record ``revision`` as the deployed one; a failure says the deploy happened and the marker is stale."""
    run = cli or deploy.run_cli
    path = marker_path(project, declared)
    marker = Marker(revision, declared.branch, datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"))
    env = deploy.child_environment(context)
    parent = path.rsplit("/", 1)[0] or "/"
    with tempfile.TemporaryDirectory() as folder:
        local = Path(folder) / "marker.json"
        descriptor = os.open(local, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(marker.to_dict(), handle, sort_keys=True)
        steps = (
            ["workspace", "mkdirs", parent, *_scope(context, None)],
            [
                "workspace",
                "import",
                path,
                "--file",
                str(local),
                "--format",
                "AUTO",
                "--overwrite",
                *_scope(context, None),
            ],
        )
        for args in steps:
            result = run(args, project, env)
            if result.returncode != 0:
                detail = (result.stderr or result.stdout).strip().splitlines()
                msg = (
                    f"the deploy succeeded but the marker {path} could not be written "
                    f"({detail[-1] if detail else 'no output'}); it still names the previous revision"
                )
                raise ConfigError(msg)
    return marker


def _refuse(declared: TargetNames, reason: str) -> DeployGuardError:
    return DeployGuardError(f"deploy to protected target {declared.name!r} refused: {reason}")


def _check_tree(project: Path, declared: TargetNames, run: GitRunner) -> None:
    code, status = run(["status", "--porcelain"], project)
    if code != 0:
        raise _refuse(declared, f"cannot read the working tree state ({status or 'git failed'})")
    if status:
        files = [line[3:] for line in status.splitlines()]
        shown = ", ".join(files[:SHOWN_FILES]) + (
            f" and {len(files) - SHOWN_FILES} more" if len(files) > SHOWN_FILES else ""
        )
        raise _refuse(declared, f"the working tree is not clean ({shown}); commit or remove the changes")


def _check_level(project: Path, declared: TargetNames, head: str, run: GitRunner) -> None:
    code, fetched = run(["fetch", "origin", declared.branch], project)
    if code != 0:
        raise _refuse(declared, f"cannot fetch origin/{declared.branch} ({fetched or 'git failed'})")
    code, tip = run(["rev-parse", f"origin/{declared.branch}"], project)
    if code != 0 or not tip:
        raise _refuse(declared, f"origin/{declared.branch} does not exist")
    if tip != head:
        raise _refuse(
            declared, f"head {head[:12]} is not level with origin/{declared.branch} ({tip[:12]}); update the checkout"
        )


def _check_plan(declared: TargetNames, head: str, plan_revision: str | None) -> None:
    if plan_revision is None:
        raise _refuse(declared, "the saved plan records no revision; save it again with `bundle plan --save`")
    if plan_revision != head:
        raise _refuse(
            declared, f"the saved plan was made at {plan_revision[:12]}, not at head {head[:12]}; plan again and review"
        )


def _check_forward(project: Path, declared: TargetNames, head: str, marker: Marker | None, run: GitRunner) -> None:
    if marker is None or marker.revision == head:
        return
    code, _ = run(["merge-base", "--is-ancestor", marker.revision, head], project)
    if code == 1:
        raise _refuse(declared, f"head {head[:12]} would move the deployed revision {marker.revision[:12]} backwards")
    if code != 0:
        raise _refuse(
            declared,
            f"the deployed revision {marker.revision[:12]} is unknown to this checkout, so a forward move "
            "cannot be proved; fetch it or update the checkout",
        )


def check_deploy(  # noqa: PLR0913 - the injectable runners and the plan switch are keyword-only settings
    project: Path,
    context: ExecutionContext,
    declared: TargetNames,
    *,
    plan_revision: str | None,
    check_plan: bool = True,
    git: GitRunner | None = None,
    cli: CliRunner | None = None,
) -> str:
    """Enforce the four conditions and return the head revision being deployed.

    ``check_plan`` is false for a caller that deploys a plan it computed a moment ago (no saved plan exists).
    """
    run = git or run_git
    if not declared.branch:
        raise _refuse(declared, 'the target declares no branch; add `branch = "<name>"` to its [targets] table')
    _check_tree(project, declared, run)
    head = head_revision(project, run)
    _check_level(project, declared, head, run)
    if check_plan:
        _check_plan(declared, head, plan_revision)
    _check_forward(project, declared, head, read_marker(project, context, declared, cli), run)
    return head
