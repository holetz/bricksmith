"""Find the roots of a project (its checkout and git worktrees) and gather every source's sessions."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import TYPE_CHECKING

from bricksmith.portal.agent_sessions.model import Scan

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    from bricksmith.portal.agent_sessions.model import Source


def roots(project: Path) -> list[Path]:
    """Return the project directory plus its git worktrees (just the project when git cannot answer)."""
    found = [project.resolve()]
    try:
        out = subprocess.run(  # noqa: S603 - fixed git argv, no shell
            ["git", "-C", str(project), "worktree", "list", "--porcelain"],  # noqa: S607
            capture_output=True, text=True, check=False, timeout=10,
        ).stdout  # fmt: skip
    except (OSError, subprocess.SubprocessError):
        return found
    for line in out.splitlines():
        if line.startswith("worktree "):
            path = Path(line.removeprefix("worktree ")).resolve()
            if path not in found:
                found.append(path)
    return found


def under(directory: str, root_list: Sequence[Path]) -> bool:
    """Return whether ``directory`` is one of ``root_list`` or inside one."""
    path = Path(directory)
    return any(path == r or r in path.parents for r in root_list)


def scan(sources: Iterable[Source], root_list: Sequence[Path]) -> Scan:
    """Read every present source; a source that raises is named as unread; newest activity first."""
    result = Scan()
    for source in sources:
        try:
            if source.exists():
                result.extend(source.read(root_list))
        except Exception as error:  # noqa: BLE001 - one source failing never hides the other
            result.failed(source.name, error)
    result.sessions.sort(key=lambda s: (-s.last_activity, s.id))
    return result
