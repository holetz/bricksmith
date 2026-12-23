"""SessionStart hook: point a compacted session back at the spec it was building.

It shares the adopt-worktree pair and answers only when `source` is `compact`.

A compaction drops which spec and task the session was on. The work branch carries the id —
`plan/<id>-<handle>`, or `<type>/<id>-<handle>` — so this body reads `.git/HEAD` (no subprocess),
and answers a constant pointer to `cq specs status <id>`. Anywhere else (the base, a detached HEAD, no repository, any
failure) it prints `{}`: absence is a no-op, never a block.
"""
import json
import os
import re

# The prefixes of `quenching/common/workref.py`; a name led by a date is no spec's.
BRANCH = re.compile(r"ref: refs/heads/((?:plan|feat|fix|hotfix|refactor|perf|docs|test|ci|build|chore|style|revert)/"
                    r"(?!\d{4}-\d{2}-\d{2})([0-9]+))(?:-[^\s/]*)?\s*$")


def _head(directory: str) -> str | None:
    """The text of `HEAD` for the checkout at or above `directory`, a linked worktree included."""
    walk = os.path.realpath(directory)
    while True:
        git = os.path.join(walk, ".git")
        if os.path.isdir(git):
            return _read(os.path.join(git, "HEAD"))
        if os.path.isfile(git):
            pointer = _read(git) or ""
            if pointer.startswith("gitdir:"):
                return _read(os.path.join(os.path.dirname(git), pointer[7:].strip(), "HEAD"))
            return None
        parent = os.path.dirname(walk)
        if parent == walk:
            return None
        walk = parent


def _read(path: str) -> str | None:
    try:
        with open(path, encoding="utf-8") as handle:
            return handle.read().strip()
    except OSError:
        return None


def decide(raw: str) -> dict:
    try:
        event = json.loads(raw)
        if event.get("source") != "compact":
            return {}
        head = _head(event.get("cwd") or os.getcwd())
        found = BRANCH.match(head or "")
        if not found:
            return {}
        work, spec = found.groups()
        return {"hookSpecificOutput": {
            "hookEventName": "SessionStart",
            "additionalContext": (f"quenching: this session was building spec {spec} (branch "
                                  f"{work}-…). Run `cq specs status {spec}` to see its stage "
                                  "and next task before continuing.")}}
    except Exception:
        return {}
