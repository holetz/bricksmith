"""The slots git can no longer reach because a folder moved, and the command that repairs them.

Git keeps absolute paths on both sides of a worktree: `worktrees/<name>/gitdir` names the slot and
the slot's `.git` names that entry. A slot is moved when a folder with its name sits in the
equivalent place (the registered path, `<primary>/.worktrees/` or beside the primary), its `.git`
points at an entry of the SAME name, and one side is dead: the registered path is gone, or the
entry it points at is. That `.git` is the proof, so an unrelated folder is never named, nor is a
copy of a repository whose original still stands. Read only: nothing is repaired or removed."""
from __future__ import annotations

import os
import re

from quenching.common.git import SAFE, _git_run, real_git_path
from quenching.common.output import shell_line
from quenching.common.paths import native_path
from quenching.common.slot_paths import inside_dir
from quenching.common.worktree_list import worktree_list

_SLOT = re.compile(r".+-slot-\d+$")


def _pointer(file: str, prefix: str = "") -> str | None:
    """The path a one-line git pointer file names, or None when it cannot be read as one."""
    try:
        with open(file, "rb") as stream:
            text = os.fsdecode(stream.read()).strip()
    except OSError:
        return None
    return native_path(text.removeprefix(prefix)) if text.startswith(prefix) and text else None


def _found(entry: str, primary: str) -> str | None:
    """Where the broken slot of the registry entry `entry` sits now, or None when it is not one."""
    pointer = _pointer(os.path.join(entry, "gitdir"))
    if pointer is None:
        return None
    registered = os.path.dirname(os.path.normpath(os.path.join(entry, pointer)))
    name = os.path.basename(registered)
    if not _SLOT.match(name):
        return None
    gone = not os.path.lexists(registered)
    places = [os.path.join(inside_dir(primary), name),
              os.path.join(os.path.dirname(primary), name)] if gone else [registered]
    for place in places:
        link = os.path.join(place, ".git")
        target = _pointer(link, "gitdir: ") if os.path.isfile(link) else None
        if target is None:
            continue
        target = os.path.normpath(os.path.join(place, target))
        if os.path.basename(target) == os.path.basename(entry) \
                and (gone or not os.path.isdir(target)):
            return place
    return None


def moved_slots(cwd: str, primary: str | None = None) -> dict | None:
    """`{slots: [{path}], repair, message}` of the slots a folder move broke, else None.
    `primary` is the caller's, when it already listed the worktrees."""
    if primary is None:
        trees = worktree_list(cwd)
        primary = trees[0]["path"] if trees else None
    code, out, _err = _git_run(cwd, *SAFE, "rev-parse", "--git-common-dir")
    if primary is None or code != 0:
        return None
    primary = os.path.realpath(primary)
    registry = os.path.join(real_git_path(cwd, out.strip()), "worktrees")
    try:
        names = sorted(os.listdir(registry))
    except OSError:
        return None
    paths = [found for name in names
             if (found := _found(os.path.join(registry, name), primary))]
    if not paths:
        return None
    repair = shell_line(["git", "-C", primary, "worktree", "repair", *paths])
    message = (f"{len(paths)} slot(s) unreachable because the folder moved: {', '.join(paths)}; "
               f"repair with: {repair}")
    own = re.compile(re.escape(os.path.basename(primary)) + r"-slot-\d+$")
    if renamed := [p for p in paths if not own.match(os.path.basename(p))]:
        message += (f" — the repository folder was renamed, so after the repair {', '.join(renamed)} "
                    "stays listed as `legacy`, outside the slot pool")
    return {"slots": [{"path": path} for path in paths], "repair": repair, "message": message}
