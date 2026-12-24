"""Worktrees of a repository, read from git's own files — no process is opened.

`cq git stale` reports on what git registers; this module answers "which worktrees does this
repository have, and which transcript folder does each one own" for callers that may not spawn
`git` (a portal GET)."""
from __future__ import annotations

import os

from quenching.common.paths import claude_project_name
from quenching.common.slot_paths import slot_number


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


def worktree_branch(gitdir: str) -> str | None:
    """The branch a gitdir's HEAD names, or None when HEAD is detached or unreadable."""
    head = (_read_path(os.path.join(gitdir, "HEAD")) or "").strip()
    prefix = "ref: refs/heads/"
    return head[len(prefix):] if head.startswith(prefix) else None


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


def same_repository(where, cwd) -> bool:
    """Whether a session that ran in `where` may be picked unasked from `cwd`: the same directory,
    or one of the same repository. A repository nested under `cwd` is another project."""
    if os.path.realpath(where) == os.path.realpath(cwd):
        return True
    common = _common_dir(os.fspath(cwd))
    return common is not None and common == _common_dir(os.fspath(where))


def removed_slot(where, cwd) -> bool:
    """Whether `where` is, or sits in, a `<main>-slot-N` of `cwd`'s repository that is gone from
    disk: the name is all that still ties it to the repository once git has forgotten it."""
    checkout = _common_dir(os.fspath(cwd))
    main = checkout and _main_path(checkout, os.fspath(cwd))
    if not main:
        return False
    main = os.path.realpath(main)
    path = os.path.realpath(where)
    while path != os.path.dirname(path):
        if slot_number(main, path) is not None:
            return not os.path.exists(path)
        path = os.path.dirname(path)
    return False


def foreign_to(asked):
    """`foreign(where)`: whether a session in `where` is outside the repository of `asked`, the one
    directory the caller named. Outside any repository, `asked` claims all that lies under it."""
    if _checkout_root(os.fspath(asked)) is None:
        return lambda where: False
    return lambda where: not same_repository(where, asked)


def _main_path(common: str, root: str) -> str | None:
    """The main checkout of a common dir: its parent when named `.git`, else `core.worktree`,
    else the checkout discovery started from when it holds the common dir itself."""
    if os.path.basename(common) == ".git":
        return os.path.dirname(common)
    for line in (_read_path(os.path.join(common, "config")) or "").split("\n"):
        key, _, value = line.partition("=")
        if key.strip() == "worktree" and value.strip():
            return os.path.realpath(os.path.join(common, value.strip()))
    checkout = _checkout_root(root)
    if checkout and worktree_gitdir(os.path.join(checkout, ".git")) == common:
        return checkout
    return None


def list_worktrees(root: str) -> list[dict]:
    """`[{path, branch, main}]` for the repository `root` belongs to, main worktree first.

    `root` may be the main checkout or any linked worktree. An entry whose gitdir file is
    unreadable or whose directory is gone is skipped: reporting orphans is `cq git stale`'s."""
    common = _common_dir(os.fspath(root))
    if not common:
        return []
    main = _main_path(common, os.fspath(root))
    found = [{"path": main, "branch": worktree_branch(common), "main": True}] if main else []
    base = os.path.join(common, "worktrees")
    try:
        names = sorted(os.listdir(base))
    except OSError:
        names = []
    linked = []
    for name in names:
        entry = os.path.join(base, name)
        pointer = (_read_path(os.path.join(entry, "gitdir")) or "").strip()
        if not pointer:
            continue
        path = os.path.dirname(os.path.normpath(os.path.join(entry, pointer)))
        if os.path.isdir(path):
            linked.append({"path": path, "branch": worktree_branch(entry), "main": False})
    return found + sorted(linked, key=lambda row: row["path"])


def session_slug(path) -> str:
    """The `~/.claude/projects/` folder name for a cwd — the direct direction only."""
    return claude_project_name(path)


def with_slugs(worktrees: list[dict]) -> list[dict]:
    return [{**row, "slug": session_slug(row["path"])} for row in worktrees]
