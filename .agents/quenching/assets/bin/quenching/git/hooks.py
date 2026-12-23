"""`cq git hooks` — point this clone's `core.hooksPath` at the githooks `cq deploy` ships.

The deploy writes no git configuration, so a fresh clone runs none of `shared.git.protectBranches`,
`shared.git.subjectPatterns` or `shared.gitIdentity`. Preview by default; `--write` sets the local
`core.hooksPath`. A `core.hooksPath` that already points elsewhere is never overwritten: the verb
refuses (exit 2) and names what those hooks must call. Exit 0 active or written, 2 refusal."""
from __future__ import annotations

import os
import subprocess

from quenching.common.opencode_guard import GITHOOKS, HOOKS, _shipped
from quenching.common.output import emit, refuse


def _local_hooks_path(root: str) -> str:
    done = subprocess.run(["git", "-C", root, "config", "--local", "--get", "core.hooksPath"],
                          capture_output=True, text=True, encoding="utf-8", errors="replace")
    return done.stdout.strip() if done.returncode == 0 else ""


def cmd_hooks(args) -> int:
    root = os.getcwd()
    if not os.path.isdir(os.path.join(root, GITHOOKS)):
        return refuse({"code": "git-hooks-not-deployed",
                       "message": f"{GITHOOKS} is not in this clone",
                       "remedy": "run `cq deploy --write` first"}, args.json)
    current = _local_hooks_path(root)
    if current and not _shipped(root, current):
        return refuse({"code": "git-hooks-path-foreign",
                       "message": f"core.hooksPath is {current}; it is never overwritten",
                       "remedy": f"make the hooks in {current} ({', '.join(HOOKS)}) call the "
                                 f"matching script in {GITHOOKS}"}, args.json)
    command = f"git config --local core.hooksPath {GITHOOKS}"
    if current:
        emit(args.json, {"ok": True, "active": True, "written": False, "hooksPath": current},
             f"githooks already active: core.hooksPath {current}")
        return 0
    if args.write:
        subprocess.run(["git", "-C", root, "config", "--local", "core.hooksPath", GITHOOKS],
                       check=True)
    emit(args.json, {"ok": True, "active": args.write, "written": args.write,
                     "hooksPath": GITHOOKS if args.write else None, "command": command},
         f"githooks active: core.hooksPath {GITHOOKS}" if args.write
         else f"preview, nothing written; to activate run: {command} (or `cq git hooks --write`)")
    return 0
