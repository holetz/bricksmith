"""SessionStart hook: say once, at the start, that the deployed surface of this checkout is of another
version than the one on the remote base branch.

A worktree cut before an upgrade keeps running the old hooks, commands and `cq` until it is rebased,
and nothing else says so. This body reads `.agents/quenching/VERSION` of the checkout and the same
file of the remote base ref (`origin/<shared.git.integrationBranch>`, else the `origin/HEAD` branch,
else `origin/main`) from the local object database: no `fetch`, each git process capped at 5 seconds.
Different versions → a constant `additionalContext` carrying both and the command that updates the
worktree. Equal, absent, a source repository whose `quenching/VERSION` equals the deployed one, an
unreadable base or any failure → `{}`.

Runs under Claude Code and the GitHub Copilot harness. Fails open: any crash prints `{}`.
"""
import json
import os
import shlex
import subprocess
import sys

VERSION = os.path.join(".agents", "quenching", "VERSION")
SOURCE = os.path.join("quenching", "VERSION")
TIMEOUT = 5


def _read(path: str) -> str | None:
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            return handle.read().strip() or None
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


def _git(root: str, *args: str) -> str | None:
    try:
        done = subprocess.run(["git", "-C", root, *args], capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=TIMEOUT)
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout.strip() if done.returncode == 0 else None


def _integration_branch(root: str) -> str | None:
    text = _read(os.path.join(root, ".agents", "quenching.json"))
    try:
        shared = json.loads(text or "{}").get("shared")
        value = shared["git"]["integrationBranch"]
    except (ValueError, TypeError, KeyError, AttributeError):
        return None
    return value if isinstance(value, str) and value else None


def _base_ref(root: str) -> str:
    branch = _integration_branch(root)
    if branch:
        return f"origin/{branch}"
    head = _git(root, "symbolic-ref", "--short", "refs/remotes/origin/HEAD")
    return head if head and head.startswith("origin/") else "origin/main"


def decide(raw: str) -> dict:
    try:
        event = json.loads(raw) if raw.strip() else {}
        root = _root(_cwd(event if isinstance(event, dict) else {}))
        if root is None:
            return {}
        local = _read(os.path.join(root, VERSION))
        if local is None or local == _read(os.path.join(root, SOURCE)):
            return {}
        ref = _base_ref(root)
        remote = _git(root, "show", f"{ref}:{VERSION.replace(os.sep, '/')}")
        remote = remote.splitlines()[0].strip() if remote else None
        if not remote or remote == local:
            return {}
        word = shlex.quote(ref)  # a branch name may hold `$(…)`; this body imports nothing of `cq`
        message = (f"quenching: the surface deployed in this checkout is {local} but {ref} carries "
                   f"{remote}, so its hooks, commands and `cq` are not the base's. Update the "
                   f"worktree with `git merge {word}` or `git rebase {word}`.")
        return {"hookSpecificOutput": {"hookEventName": "SessionStart",
                                       "additionalContext": message}}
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
