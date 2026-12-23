"""Whether the deployed surface of this checkout is of another version than the remote base's, for `cq doctor`.

The same comparison the `warn-surface-version` SessionStart hook makes: `.agents/quenching/VERSION`
of the checkout against the one of `origin/<shared.git.integrationBranch>` (else the `origin/HEAD`
branch, else `origin/main`), read from the local object database with no `fetch`. Report only:
nothing here writes, and it never changes the doctor's exit code."""
from __future__ import annotations

import os
import subprocess

from quenching.common.config import load_config, namespace
from quenching.common.output import shell_line

VERSION = ".agents/quenching/VERSION"
SOURCE = "quenching/VERSION"
TIMEOUT = 5


def _read(path: str) -> str | None:
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            return handle.read().strip() or None
    except OSError:
        return None


def _git(root: str, *args: str) -> str | None:
    try:
        done = subprocess.run(["git", "-C", root, *args], capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=TIMEOUT)
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout.strip() if done.returncode == 0 else None


def _base_ref(root: str) -> str:
    git = namespace(load_config(root, detect_provider_info=False), "shared").get("git")
    branch = git.get("integrationBranch") if isinstance(git, dict) else None
    if isinstance(branch, str) and branch:
        return f"origin/{branch}"
    head = _git(root, "symbolic-ref", "--short", "refs/remotes/origin/HEAD")
    return head if head and head.startswith("origin/") else "origin/main"


def report(root: str) -> dict | None:
    """`{local, base, ref}` when the two versions differ, else None (absent, equal or unreadable)."""
    local = _read(os.path.join(root, *VERSION.split("/")))
    if local is None or local == _read(os.path.join(root, *SOURCE.split("/"))):
        return None
    ref = _base_ref(root)
    shown = _git(root, "show", f"{ref}:{VERSION}")
    base = shown.splitlines()[0].strip() if shown else None
    if not base or base == local:
        return None
    return {"local": local, "base": base, "ref": ref}


def line(found: dict) -> str:
    return (f"surface: {found['local']} deployed here, {found['base']} on {found['ref']} — update "
            f"the worktree with `{shell_line(['git', 'merge', found['ref']])}` or "
            f"`{shell_line(['git', 'rebase', found['ref']])}`")
