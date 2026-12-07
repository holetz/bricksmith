"""The compute policy: which compute a target allows, per caller, checked by every launch path.

```toml
[targets.prod]
compute = ["serverless"]                       # allowed for every caller
[targets.prod.origin_compute]
"pipeline-principal" = ["serverless", "job-cluster:*"]   # replaces the list above for that origin
```

Compute names are ``serverless``, ``cluster:<id>`` and ``job-cluster:<key>`` (a bundle job's declared classic
cluster); an entry matches exactly or with ``*`` globs. A target that declares neither key has no policy. The caller's
origin is looked up only when the target declares ``origin_compute``, and an unknown origin fails closed.
"""

from __future__ import annotations

from fnmatch import fnmatchcase
from typing import TYPE_CHECKING

from bricksmith import protection
from bricksmith.context import DEFAULT_COMPUTE
from bricksmith.errors import AuthorizationError
from bricksmith.tasks.project import load_project

if TYPE_CHECKING:
    from collections.abc import Iterable
    from pathlib import Path

    from bricksmith.context import ExecutionContext
    from bricksmith.protection import PrincipalLookup
    from bricksmith.tasks.project import TargetNames

__all__ = ["DEFAULT_COMPUTE", "ComputePolicyError", "check_compute", "check_computes", "has_policy", "job_compute"]


class ComputePolicyError(AuthorizationError):
    """A launch asked for a compute the target's policy does not allow."""

    code = "compute_not_allowed"


def job_compute(cluster_key: str | None) -> str:
    """Return the compute name of a bundle job: ``serverless``, or ``job-cluster:<key>`` for a declared cluster."""
    return f"job-cluster:{cluster_key}" if cluster_key else DEFAULT_COMPUTE


def _allowed(declared: TargetNames, origin: str | None) -> tuple[str, ...] | None:
    if origin is not None:
        for name, names in declared.origin_compute.items():
            if name.casefold() == origin.casefold():
                return names
    return declared.compute or None


def _policy_target(project_root: Path | str, context: ExecutionContext) -> TargetNames | None:
    if not context.bundle_target:
        return None
    declared = load_project(project_root).targets.get(context.bundle_target)
    if declared is None or not (declared.compute or declared.origin_compute):
        return None
    return declared


def has_policy(project_root: Path | str, context: ExecutionContext) -> bool:
    """Tell whether the context's target declares a compute policy."""
    return _policy_target(project_root, context) is not None


def check_computes(
    project_root: Path | str,
    context: ExecutionContext,
    computes: Iterable[str],
    *,
    lookup: PrincipalLookup | None = None,
) -> None:
    """Refuse the launch unless every compute in ``computes`` is allowed for the context's target and caller.

    A target without a policy, or an unset target, passes without any identity lookup.
    """
    declared = _policy_target(project_root, context)
    if declared is None:
        return
    origin = (lookup or protection.workspace_principal)(context) if declared.origin_compute else None
    allowed = _allowed(declared, origin)
    if allowed is None:
        return
    for compute in dict.fromkeys(computes):
        if not any(fnmatchcase(compute, pattern) for pattern in allowed):
            who = f" for origin {origin!r}" if origin is not None else ""
            msg = (
                f"compute {compute!r} refused on target {declared.name!r}{who}: allowed compute is {', '.join(allowed)}"
            )
            raise ComputePolicyError(msg)


def check_compute(
    project_root: Path | str,
    context: ExecutionContext,
    compute: str | None = None,
    *,
    lookup: PrincipalLookup | None = None,
) -> None:
    """Refuse one launch on ``compute`` (default: the context's own compute); see :func:`check_computes`."""
    check_computes(project_root, context, [compute or context.compute], lookup=lookup)
