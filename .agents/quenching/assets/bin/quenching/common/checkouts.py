"""Which repository a directory belongs to, read from git's own files."""
from __future__ import annotations

import os

from quenching.common.git import GIT_LOCATION_ENV, _git_run


def _read_path(path: str) -> str | None:
    """The text of a git file that names a path, decoded as the system spells paths: a directory
    name need not be UTF-8. None when it is unreadable or holds what no path can."""
    try:
        with open(path, "rb") as stream:
            text = os.fsdecode(stream.read()).rstrip("\r\n")
    except (OSError, ValueError):
        return None
    return None if "\0" in text else text


def worktree_gitdir(git_file: str) -> str | None:
    """The real gitdir a linked worktree's `.git` file points at."""
    value = next((line[len("gitdir:"):].strip() for line in (_read_path(git_file) or "").split("\n")
                  if line.startswith("gitdir:")), "")
    if not value:
        return None
    if not os.path.isabs(value):
        value = os.path.join(os.path.dirname(git_file), value)
    return os.path.realpath(value)


def _checkout_root(start: str) -> str | None:
    """The nearest directory at or above `start` that holds a `.git` entry."""
    current = os.path.realpath(start)
    while True:
        if os.path.lexists(os.path.join(current, ".git")):
            return current
        parent = os.path.dirname(current)
        if parent == current:
            return None
        current = parent


def _common_dir(root: str) -> str | None:
    checkout = _checkout_root(root)
    if checkout is None:
        return None
    dot_git = os.path.join(checkout, ".git")
    if os.path.isdir(dot_git):
        return os.path.realpath(dot_git)
    gitdir = worktree_gitdir(dot_git)
    if not gitdir:
        return None
    value = (_read_path(os.path.join(gitdir, "commondir")) or "").strip()
    if not value:
        return gitdir
    return os.path.realpath(value if os.path.isabs(value) else os.path.join(gitdir, value))


def primary_twin(directory: str) -> str | None:
    """The same directory in the primary checkout, for one inside a linked worktree; else None."""
    checkout = _checkout_root(directory)
    if checkout is None or os.path.isdir(os.path.join(checkout, ".git")):
        return None
    common = _common_dir(checkout)
    if common is None or os.path.basename(common) != ".git":    # a submodule, or a bare repository
        return None
    return os.path.normpath(os.path.join(
        os.path.dirname(common), os.path.relpath(os.path.realpath(directory), checkout)))


def belongs_to(top: str, outer: str) -> bool:
    """Whether the repository starting at `top` is part of the one holding `outer`: one of its
    linked worktrees, a submodule, or its own git directory. Git keeps the first two inside the
    common directory of the repository they belong to; an old submodule keeps its own `.git`
    directory, and only git can tell it from an unrelated clone."""
    common = _common_dir(outer)
    if common is None:
        return False
    dot_git = os.path.join(top, ".git")
    embedded = os.path.isdir(dot_git)
    gitdir = (os.path.realpath(dot_git) if embedded else worktree_gitdir(dot_git)
              if os.path.isfile(dot_git) else os.path.realpath(top))
    if not gitdir:
        return False
    inside, base = os.path.normcase(gitdir), os.path.normcase(common)
    if inside == base or inside.startswith(base + os.sep):
        return True
    if not embedded:
        return False
    # The question is about `top`, whatever repository the caller's environment selects.
    env = {name: value for name, value in os.environ.items() if name not in GIT_LOCATION_ENV}
    code, out, _err = _git_run(top, "rev-parse", "--show-superproject-working-tree", env=env)
    parent = out.strip()
    return code == 0 and bool(parent) and (_checkout_root(parent) == _checkout_root(outer) or belongs_to(parent, outer))
