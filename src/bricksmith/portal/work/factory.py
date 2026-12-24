"""Choose the work source a project can serve: its launcher first, the store branch otherwise."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from bricksmith.portal.work.cli import QuenchingCliSource, resolve_launcher
from bricksmith.portal.work.gitstore import GitStoreSource

if TYPE_CHECKING:
    from bricksmith.portal.work.source import WorkSource


def open_work_source(root: Path | str, *, prefer_launcher: bool = True) -> WorkSource:
    """Open the CLI source when a launcher resolves, else the read-only git-store fallback."""
    project = Path(root)
    if prefer_launcher and resolve_launcher(project) is not None:
        return QuenchingCliSource(project)
    return GitStoreSource(project)


def forget(source: WorkSource | None) -> None:
    """Drop what a source keeps between reads; only the launcher's keeps something."""
    if isinstance(source, QuenchingCliSource):
        source.forget()
