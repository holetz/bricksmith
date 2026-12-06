"""Protected targets: writes and deploys reach them only from the principals the project declares.

```toml
[targets.prod]
protected = true
origins = ["pipeline-principal"]   # the workspace identities allowed to write or deploy here
```

The origin is the principal the context authenticates as, read from the workspace; nothing the caller
asserts about itself counts. A protected target is never a standing default, and the check treats a
person and an agent alike, because both reach the workspace as one principal.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from bricksmith.errors import AuthorizationError, ConfigError
from bricksmith.tasks.project import PROJECT_FILE, load_project

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from bricksmith.context import ExecutionContext
    from bricksmith.tasks.project import TargetNames

type PrincipalLookup = Callable[[ExecutionContext], str]
#: The layers that stand for a project's default rather than a deliberate choice.
DEFAULT_SOURCES = ("dotenv", "default")


class OriginError(AuthorizationError):
    """A write or deploy to a protected target came from a principal the project does not declare."""

    code = "origin_not_authorized"


def workspace_principal(context: ExecutionContext) -> str:
    """Return the principal the context authenticates as (needs the ``sdk`` extra and a reachable workspace)."""
    from bricksmith.clients import Clients  # noqa: PLC0415 - the SDK is imported only for a protected target

    try:
        name = Clients(context).workspace().current_user.me().user_name
    except ConfigError:
        raise
    except Exception as error:  # noqa: BLE001 - any SDK failure means the origin is unknown, which fails closed
        msg = f"cannot determine who is calling the workspace ({type(error).__name__}); a protected target is refused"
        raise ConfigError(msg) from None
    if not isinstance(name, str) or not name.strip():
        msg = "the workspace did not report a principal for this caller; a protected target is refused"
        raise ConfigError(msg)
    return name.strip()


def protected_target(project_root: Path | str, context: ExecutionContext) -> TargetNames | None:
    """Return the declaration of the context's bundle target when it is protected, else ``None``."""
    if not context.bundle_target:
        return None
    declared = load_project(project_root).targets.get(context.bundle_target)
    return declared if declared is not None and declared.protected else None


def check_not_default(project_root: Path | str, context: ExecutionContext) -> None:
    """Refuse a protected target that reaches the context only as a standing default (dotenv or project default)."""
    declared = protected_target(project_root, context)
    if declared is None:
        return
    source = context.sources.get("bundle_target", "unset")
    if source in DEFAULT_SOURCES:
        msg = (
            f"{PROJECT_FILE}: target {declared.name!r} is protected and cannot be a default (it came from {source}); "
            "select it explicitly with --target or BRICKSMITH_TARGET"
        )
        raise ConfigError(msg)


def require_origin(
    project_root: Path | str,
    context: ExecutionContext,
    action: str,
    *,
    lookup: PrincipalLookup | None = None,
) -> None:
    """Refuse ``action`` ("write" or "deploy") on a protected target unless the caller is a declared origin.

    An unprotected or unset target passes without any identity lookup. The refusal names the declared origins.
    """
    check_not_default(project_root, context)
    declared = protected_target(project_root, context)
    if declared is None:
        return
    principal = (lookup or workspace_principal)(context)
    if principal.casefold() in {origin.casefold() for origin in declared.origins}:
        return
    msg = (
        f"{action} to protected target {declared.name!r} refused: {principal!r} is not a declared origin "
        f"(declared origins: {', '.join(declared.origins)})"
    )
    raise OriginError(msg)
