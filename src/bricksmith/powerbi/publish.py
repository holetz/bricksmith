"""Publish a report file to a Power BI workspace: describe the change by default, perform it only when asked.

:func:`plan_publish` reads the file and the artifact root and sends nothing. :func:`publish` stores the file as an
artifact version (when an artifact root is given), uploads it with the client's service principal and polls the
import until the service reports ``Succeeded``; ``Failed`` and a timeout are a :class:`PublishError`.
"""

from __future__ import annotations

import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from bricksmith.errors import UsageError
from bricksmith.portal.bi.powerbi import CONFLICT_MODES
from bricksmith.portal.bi.semantic import SemanticError
from bricksmith.powerbi import artifacts

if TYPE_CHECKING:
    from collections.abc import Callable

    from bricksmith.portal.bi.powerbi import ImportState

SUCCEEDED, FAILED = "Succeeded", "Failed"


class PublishError(SemanticError):
    """The upload was refused, the import failed or it did not finish in time."""


class Uploader(Protocol):
    """What publishing asks of a Power BI client."""

    workspace_id: str

    def upload(self, name: str, data: bytes, filename: str, conflict: str = ...) -> str:
        """Upload ``data`` as ``name`` and return the import id."""
        ...

    def import_state(self, import_id: str) -> ImportState:
        """Return the state of one import."""
        ...


@dataclass(frozen=True)
class PublishPlan:
    """What a publish would do; nothing in it was sent or written."""

    workspace_id: str
    name: str
    file: str
    size: int
    sha256: str
    conflict: str
    artifact_root: str | None
    artifact_name: str | None
    artifact_version: int | None
    artifact_reused: bool

    def payload(self) -> dict[str, Any]:
        """Return the plan as JSON-able fields."""
        return asdict(self)


@dataclass(frozen=True)
class PublishResult:
    """What a publish did: the import, what it created and the artifact version it stored."""

    plan: PublishPlan
    import_id: str
    state: str
    reports: tuple[str, ...]
    datasets: tuple[str, ...]
    artifact: artifacts.Artifact | None

    def payload(self) -> dict[str, Any]:
        """Return the result as JSON-able fields."""
        return {
            "plan": self.plan.payload(),
            "import_id": self.import_id,
            "state": self.state,
            "reports": list(self.reports),
            "datasets": list(self.datasets),
            "artifact": self.artifact.payload() if self.artifact else None,
        }


def plan_publish(  # noqa: PLR0913 - the publish inputs, keyword-only past the file
    workspace_id: str,
    name: str,
    file: Path | str,
    *,
    conflict: str = "CreateOrOverwrite",
    artifact_root: Path | str | None = None,
    artifact_name: str | None = None,
) -> PublishPlan:
    """Describe the publish of ``file`` as ``name``; read the file and the artifact root only.

    The artifact is stored under ``artifact_name``, the file's stem by default.
    """
    source = Path(file)
    if not source.is_file():
        msg = f"{source}: not a file"
        raise UsageError(msg)
    if conflict not in CONFLICT_MODES:
        msg = f"conflict must be one of {', '.join(CONFLICT_MODES)}, got {conflict!r}"
        raise UsageError(msg)
    if not name.strip():
        msg = "the report name is empty"
        raise UsageError(msg)
    stored_as = (artifact_name or source.stem) if artifact_root else None
    version, reused = (
        artifacts.next_version(artifact_root, stored_as, source) if artifact_root and stored_as else (None, False)
    )
    return PublishPlan(
        workspace_id,
        name,
        str(source),
        source.stat().st_size,
        artifacts.sha256_of(source),
        conflict,
        str(artifact_root) if artifact_root else None,
        stored_as,
        version,
        reused,
    )


def publish(  # noqa: PLR0913 - the plan's inputs plus the injectable wait
    client: Uploader,
    plan: PublishPlan,
    *,
    poll_seconds: float = 5.0,
    timeout_seconds: float = 600.0,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> PublishResult:
    """Store the artifact (when the plan names a root), upload and wait for the import to succeed."""
    if client.workspace_id != plan.workspace_id:
        msg = f"the client targets workspace {client.workspace_id}, the plan {plan.workspace_id}"
        raise UsageError(msg)
    source = Path(plan.file)
    if artifacts.sha256_of(source) != plan.sha256:
        msg = f"{source} changed after the plan was made; plan again"
        raise UsageError(msg)
    stored = (
        artifacts.store(plan.artifact_root, plan.artifact_name, source)[0]
        if plan.artifact_root and plan.artifact_name
        else None
    )
    import_id = client.upload(plan.name, source.read_bytes(), source.name, plan.conflict)
    deadline = clock() + timeout_seconds
    while True:
        state = client.import_state(import_id)
        if state.state == SUCCEEDED:
            return PublishResult(plan, import_id, state.state, state.reports, state.datasets, stored)
        if state.state == FAILED:
            msg = f"the import of {plan.name} failed{f' ({state.error})' if state.error else ''}"
            raise PublishError(msg)
        if clock() >= deadline:
            msg = f"the import of {plan.name} did not finish within {timeout_seconds:g}s (last state {state.state})"
            raise PublishError(msg)
        sleep(poll_seconds)


__all__ = ["PublishError", "PublishPlan", "PublishResult", "Uploader", "plan_publish", "publish"]
