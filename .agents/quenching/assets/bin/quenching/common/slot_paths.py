"""Where a pool slot of a repository may sit: the one rule both places share.

A slot is a folder named `<repo>-slot-<n>`, either a sibling of the primary checkout or inside
`<primary>/.worktrees/` (`shared.worktreeSlots.location`). Recognising one reads no configuration:
a slot cut under one setting stays a slot under the other. `hooks/guard-shell.py`,
`bootstrap/bootstrap.py` and the OpenCode `judge.ts` carry copies, tied to this by their tests.
"""
from __future__ import annotations

import os
import re

INSIDE = ".worktrees"


def inside_dir(primary: str) -> str:
    """The folder that holds the slots cut inside the primary checkout."""
    return os.path.join(primary, INSIDE)


def slot_number(primary: str, path: str) -> int | None:
    """`n` when `path` is the slot `n` of `primary`, in either place, else None."""
    home, real = os.path.realpath(primary), os.path.realpath(path)
    match = re.match(re.escape(os.path.basename(home)) + r"-slot-(\d+)$", os.path.basename(real))
    parents = (os.path.dirname(home), os.path.realpath(inside_dir(home)))
    return int(match.group(1)) if match and os.path.dirname(real) in parents else None


def is_inside(primary: str, path: str) -> bool:
    """Whether `path` sits directly in `<primary>/.worktrees/`."""
    home = os.path.realpath(primary)
    return os.path.dirname(os.path.realpath(path)) == os.path.realpath(inside_dir(home))
