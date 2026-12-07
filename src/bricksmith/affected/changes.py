"""The paths a working tree changed since the merge base of a git ref, and the files the project holds.

Everything is read with fixed ``git`` argument lists (no shell); a ref that does not resolve, or a directory that is
not inside a git repository, is a :class:`~bricksmith.errors.ValidationError`.
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from bricksmith.errors import ValidationError

#: The status of a path that exists in the base and not in the working tree.
DELETED = "D"
_GIT_TIMEOUT = 60


@dataclass(frozen=True)
class Change:
    """One changed path, relative to the project root, and its status letter (``A``, ``M``, ``D`` or ``T``)."""

    path: str
    status: str


@dataclass(frozen=True)
class ChangeSet:
    """The changes of a working tree against the merge base of ``base`` and ``HEAD``.

    ``changes`` are inside the project root; ``outside`` are repository paths outside it, which select nothing.
    """

    base: str
    merge_base: str
    changes: tuple[Change, ...] = ()
    outside: tuple[str, ...] = ()

    @property
    def paths(self) -> tuple[str, ...]:
        """Return the changed paths inside the project, sorted."""
        return tuple(change.path for change in self.changes)


def _git(root: Path, *args: str) -> str:
    try:
        done = subprocess.run(  # noqa: S603 - fixed git argv, no shell
            ["git", "-C", str(root), *args],  # noqa: S607 - git from PATH
            capture_output=True,
            check=False,
            timeout=_GIT_TIMEOUT,
        )
    except (OSError, subprocess.SubprocessError) as error:
        msg = f"cannot run git: {error}"
        raise ValidationError(msg) from error
    if done.returncode != 0:
        detail = done.stderr.decode("utf-8", "replace").strip().splitlines()
        msg = f"git {args[0]} failed: {detail[-1] if detail else 'no output'}"
        raise ValidationError(msg)
    return done.stdout.decode("utf-8", "replace")


def _fields(text: str) -> list[str]:
    return [item for item in text.split("\0") if item]


def merge_base(root: Path, base: str) -> str:
    """Return the merge base of ``base`` and ``HEAD`` in the repository holding ``root``."""
    if not base or base.startswith("-"):
        msg = f"invalid base ref {base!r}"
        raise ValidationError(msg)
    sha = _git(root, "rev-parse", "--verify", "--end-of-options", f"{base}^{{commit}}").strip()
    return _git(root, "merge-base", sha, "HEAD").strip()


def changed_paths(root: Path | str, base: str) -> ChangeSet:
    """Return what the working tree under ``root`` changed since the merge base of ``base`` and ``HEAD``.

    Staged, unstaged and untracked (not ignored) files count; a rename is a deletion plus an addition.
    """
    project = Path(root).resolve()
    top = Path(_git(project, "rev-parse", "--show-toplevel").strip()).resolve()
    common = merge_base(project, base)
    found: dict[str, str] = {}
    fields = _fields(_git(top, "diff", "--name-status", "--no-renames", "-z", common, "--"))
    for status, path in zip(fields[0::2], fields[1::2], strict=True):
        found[path] = status[:1]
    for path in _fields(_git(top, "ls-files", "--others", "--exclude-standard", "-z")):
        found.setdefault(path, "A")
    prefix = PurePosixPath(project.relative_to(top).as_posix())
    inside: list[Change] = []
    outside: list[str] = []
    for path, status in sorted(found.items()):
        relative = PurePosixPath(path)
        if str(prefix) == "." or relative.is_relative_to(prefix):
            inside.append(Change(relative.relative_to(prefix).as_posix() if str(prefix) != "." else path, status))
        else:
            outside.append(path)
    return ChangeSet(base=base, merge_base=common, changes=tuple(inside), outside=tuple(outside))


def base_text(root: Path | str, commit: str, path: str) -> str | None:
    """Return the text of ``path`` (relative to ``root``) at ``commit``; ``None`` when it did not exist there."""
    try:
        return _git(Path(root).resolve(), "show", f"{commit}:./{path}")
    except ValidationError:
        return None


def project_files(root: Path | str) -> tuple[str, ...]:
    """Return the tracked and untracked (not ignored) files that exist under ``root``, relative to it, sorted."""
    project = Path(root).resolve()
    listed = _fields(_git(project, "ls-files", "--cached", "--others", "--exclude-standard", "-z"))
    return tuple(sorted({path for path in listed if (project / path).is_file()}))


__all__ = ["DELETED", "Change", "ChangeSet", "base_text", "changed_paths", "merge_base", "project_files"]
