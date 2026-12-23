"""The worktrees git registers, read once for every verb that acts on one.

`git worktree list --porcelain -z` is asked first. A git older than 2.36 does not know `-z`, so a
failed read is asked again without it; a second failure inside a repository is a refusal, never an
empty list: a pool read as empty cuts a new folder on every `acquire` and leaves every slot
unreleasable.

Without `-z` git prints the path raw, so a line break in a folder name starts a line of its own and
the path reads as another folder's, and a git older than 2.31 does not print the locks at all. Both
come from the files git keeps under `worktrees/`: no registered path may carry a line break, every
listed path must be registered there, and the lock is the one written there."""
from __future__ import annotations

import os

from quenching.common.config import GitFlowRefusal
from quenching.common.git import SAFE, _git_run, real_git_path
from quenching.common.output import REFUSAL, shell_line
from quenching.common.paths import native_path

_NO_ANSWER = (124, 127)   # a timeout, or no git to run: the second form would fail the same way


def _refusal(what: str, remedy: str) -> GitFlowRefusal:
    return GitFlowRefusal({"code": "git-worktree-list-failed", "exit": REFUSAL,
                           "message": f"{what}; nothing was changed. {remedy}"})


def _unreadable(cwd: str, what: str) -> GitFlowRefusal:
    return _refusal(what, f"Run `{shell_line(['git', '-C', cwd, 'worktree', 'list'])}`, fix what "
                          "git reports there and repeat the command")


def _whole(path: str) -> str:
    """`path`, refused when a line break in it would make it read as another one."""
    if "\n" in path:
        raise _refusal(f"the path {path!r} has a line break, which this git cannot list apart from "
                       "another path", "Rename the folder (`git worktree move` for a linked "
                                       "worktree) or use git 2.36 or newer, and repeat the command")
    return path


def _kept_locks(cwd: str) -> dict[str, str | None]:
    """`{path: lock reason or None}` of every linked worktree, from the files git keeps."""
    code, out, err = _git_run(cwd, *SAFE, "rev-parse", "--git-common-dir", raw=True)
    if code != 0:
        raise _unreadable(cwd, f"git could not name its common directory: {err.strip() or code}")
    entries = os.path.join(_whole(real_git_path(cwd, out.removesuffix("\n"))), "worktrees")
    locks: dict[str, str | None] = {}
    try:
        for name in sorted(os.listdir(entries)) if os.path.isdir(entries) else ():
            pointer, lock = (os.path.join(entries, name, leaf) for leaf in ("gitdir", "locked"))
            if not os.path.isfile(pointer):
                continue   # git does not list an entry without one
            with open(pointer, "rb") as stream:
                path = native_path(_whole(os.fsdecode(stream.read()).rstrip()).removesuffix("/.git"))
            reason = None
            if os.path.isfile(lock):
                with open(lock, "rb") as stream:
                    reason = stream.read().decode("utf-8", "surrogateescape").strip()
            if locks.get(path) is None:
                locks[path] = reason
    except OSError as exc:
        raise _unreadable(cwd, f"the registered worktrees could not be read: {exc}") from exc
    return locks


def _outside_repository(cwd: str) -> bool:
    """Whether no folder from `cwd` up is a repository: there is nothing to list, not a failure.
    Read from the disk, since git gives the same exit code to a repository it cannot open."""
    if os.environ.get("GIT_DIR"):
        return False
    here = os.path.realpath(cwd)
    while True:
        bare = os.path.isfile(os.path.join(here, "HEAD")) \
            and os.path.isdir(os.path.join(here, "objects"))
        if bare or os.path.lexists(os.path.join(here, ".git")):
            return False
        parent = os.path.dirname(here)
        if parent == here:
            return True
        here = parent


def _record(fields: list[str]) -> dict:
    row = {"path": "", "head": None, "branch": None, "detached": False, "locked": None,
           "prunable": False}
    for field in fields:
        key, _, value = field.partition(" ")
        if key == "worktree":
            row["path"] = native_path(value)
        elif key == "HEAD":
            row["head"] = value
        elif key == "branch":
            row["branch"] = value.removeprefix("refs/heads/")
        elif key == "detached":
            row["detached"] = True
        elif key == "locked":
            row["locked"] = value
        elif key == "prunable":
            row["prunable"] = True
    return row


def worktree_list(cwd: str) -> list[dict]:
    """`{path, head, branch, detached, locked, prunable}` of every registered worktree, the primary
    first; `branch` is None when detached, `locked` is the reason (`""` for none given) or None.
    `[]` outside a repository. Raises `GitFlowRefusal` when git does not answer inside one, or the
    answer names no path for certain."""
    argv = (*SAFE, "worktree", "list", "--porcelain")
    code, out, err = _git_run(cwd, *argv, "-z", raw=True)
    plain = code != 0 and code not in _NO_ANSWER
    if plain:
        code, out, err = _git_run(cwd, *argv, raw=True)
    if code != 0:
        if _outside_repository(cwd):
            return []
        raise _unreadable(cwd, f"git could not list the worktrees: {err.strip() or code}")
    end = "\n" if plain else "\0"
    rows = [_record(record.split(end)) for record in out.split(end * 2) if record]
    if plain:
        locks = _kept_locks(cwd)
        for row in rows[1:]:
            if row["path"] not in locks:
                raise _refusal(f"git listed {row['path']!r}, which is not a registered worktree",
                               "Repeat the command; if it refuses again, `git worktree repair` "
                               "rewrites the registered paths")
            row["locked"] = locks[row["path"]]
    return rows
