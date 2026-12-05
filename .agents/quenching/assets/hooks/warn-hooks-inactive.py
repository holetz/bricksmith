"""SessionStart hook: say once, at the start, that the git hooks the repository ships are inactive.

The shipped githooks (`.agents/quenching/assets/githooks`: leak, identity and commit-msg checks) run
only when a clone points `core.hooksPath` at them, and nothing else says it did not. This body reads
`core.hooksPath` straight from the text of the common `.git/config` (no process) and, when the
repository ships githooks and the key is absent, returns a constant `additionalContext` carrying the
activation command. With the key set, no shipped githooks, or any failure, it prints `{}`.

Runs under Claude Code and the GitHub Copilot harness. Fails open: any crash prints `{}`.
"""
import json
import os
import re
import sys

GITHOOKS = os.path.join(".agents", "quenching", "assets", "githooks")
KEY = re.compile(r"^[ \t]*hookspath[ \t]*=", re.I | re.M)
MESSAGE = ("quenching: this repository ships git hooks (leak, identity and commit-message checks) "
           "and this clone has not activated them, so a commit or push is not checked. Activate "
           "them once with `git config core.hooksPath .agents/quenching/assets/githooks`.")


def _read(path: str) -> str | None:
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            return handle.read()
    except OSError:
        return None


def _cwd(event: dict) -> str:
    for key in ("cwd", "workingDirectory", "working_directory"):
        value = event.get(key)
        if isinstance(value, str) and os.path.isdir(value):
            return value
    return os.getcwd()


def _root(cwd: str) -> str | None:
    walk = os.path.realpath(cwd)
    while not os.path.exists(os.path.join(walk, ".git")):
        parent = os.path.dirname(walk)
        if parent == walk:
            return None
        walk = parent
    return walk


def _common_dir(root: str) -> str | None:
    """The git dir holding the shared `config`: `.git` itself, or a linked worktree's commondir."""
    dot = os.path.join(root, ".git")
    if os.path.isdir(dot):
        return dot
    text = _read(dot)
    if text is None or not text.startswith("gitdir:"):
        return None
    git_dir = os.path.normpath(os.path.join(root, text[len("gitdir:"):].strip()))
    common = _read(os.path.join(git_dir, "commondir"))
    return os.path.normpath(os.path.join(git_dir, common.strip())) if common else git_dir


def decide(raw: str) -> dict:
    try:
        event = json.loads(raw) if raw.strip() else {}
        root = _root(_cwd(event if isinstance(event, dict) else {}))
        if root is None or not os.path.isdir(os.path.join(root, GITHOOKS)):
            return {}
        common = _common_dir(root)
        config = _read(os.path.join(common, "config")) if common else None
        if config is None or KEY.search(config):
            return {}
        return {"hookSpecificOutput": {"hookEventName": "SessionStart",
                                       "additionalContext": MESSAGE}}
    except Exception:
        return {}


def main() -> None:
    try:
        out = decide(sys.stdin.read())
    except Exception:
        out = {}
    print(json.dumps(out))
    sys.exit(0)


if __name__ == "__main__":
    main()
