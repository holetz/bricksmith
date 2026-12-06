"""Deterministic volume subpaths for one model: tables, tracking temporary files and artifacts.

``ModelVolumePaths`` maps a model id inside an explicit volume to three relative directories. The names derive only
from the declared prefix and model, so reruns and other processes agree on them. Directories are created by
``ensure`` and only for a development environment; any other environment gets a refusal, because the layout of a
shared or production volume is provisioned by the deployment, never as a side effect of a task.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from bricksmith.io.volumes import validate_relative
from bricksmith.mlops.errors import ModelError

if TYPE_CHECKING:
    from collections.abc import Collection

    from bricksmith.io.volumes import ArtifactStore

#: Environments where a task may create the layout (the context environment name).
DEV_ENVIRONMENTS = ("free", "dev")
DEFAULT_PREFIX = "models"
SUBPATHS = ("tables", "tracking", "artifacts")


@dataclass(frozen=True)
class ModelVolumePaths:
    """The relative ``tables``, ``tracking`` and ``artifacts`` directories of one model."""

    model: str
    prefix: str = DEFAULT_PREFIX

    def __post_init__(self) -> None:
        """Require an identifier model and a valid relative prefix."""
        if not self.model.isidentifier():
            msg = f"model must be an explicit identifier, got {self.model!r}"
            raise ModelError(msg)
        object.__setattr__(self, "prefix", validate_relative(self.prefix))

    @property
    def root(self) -> str:
        """Return ``<prefix>/<model>``."""
        return f"{self.prefix}/{self.model}"

    @property
    def tables(self) -> str:
        """Directory for table exports and staged table data."""
        return f"{self.root}/tables"

    @property
    def tracking(self) -> str:
        """Directory for temporary files of the tracking server (safe to clear)."""
        return f"{self.root}/tracking"

    @property
    def artifacts(self) -> str:
        """Directory for model artifacts."""
        return f"{self.root}/artifacts"

    def all(self) -> tuple[str, str, str]:
        """Return the three directories in a fixed order."""
        return (self.tables, self.tracking, self.artifacts)

    def ensure(
        self, store: ArtifactStore, environment: str, *, dev_environments: Collection[str] = DEV_ENVIRONMENTS
    ) -> dict[str, str]:
        """Create the three directories and return their absolute paths, only when ``environment`` is a dev one."""
        if environment not in dev_environments:
            msg = (
                f"environment {environment!r} is not a development environment "
                f"({', '.join(sorted(dev_environments))}): the model volume layout is not created here"
            )
            raise ModelError(msg)
        return {name: store.mkdir(getattr(self, name)) for name in SUBPATHS}
