"""Find the roots of a project (its checkout and git worktrees) and gather every source's sessions."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import TYPE_CHECKING

from bricksmith.portal.agent_sessions.model import Scan, Unread
from bricksmith.portal.reasons import one_line

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    from bricksmith.portal.agent_sessions.model import Source


#: The name of the worktree list among the unread sources, and how long git may take to answer it (seconds).
WORKTREES = "worktrees"
GIT_SECONDS = 10


def roots(project: Path) -> tuple[list[Path], Unread | None]:
    """Return the project directory plus its git worktrees, and why git could not list them (``None`` when it did).

    A project outside git has no worktree to list, so nothing is unread there.
    """
    found = [project.resolve()]
    reason = out = ""
    try:
        done = subprocess.run(  # noqa: S603 - fixed git argv, no shell
            ["git", "-C", str(project), "worktree", "list", "--porcelain"],  # noqa: S607
            capture_output=True, text=True, check=False, timeout=GIT_SECONDS,
        )  # fmt: skip
        out = done.stdout
        if done.returncode:
            reason = f"git: {one_line(done.stderr) or f'exit code {done.returncode}'}"
    except subprocess.TimeoutExpired:
        reason = f"git did not answer in {GIT_SECONDS} s"
    except (OSError, subprocess.SubprocessError) as error:
        reason = f"git could not run: {getattr(error, 'strerror', None) or one_line(str(error))}"
    if reason:
        in_git = any((folder / ".git").exists() for folder in (found[0], *found[0].parents))
        return found, Unread(WORKTREES, reason) if in_git else None
    for line in out.splitlines():
        if line.startswith("worktree "):
            path = Path(line.removeprefix("worktree ")).resolve()
            if path not in found:
                found.append(path)
    return found, None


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
