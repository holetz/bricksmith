"""`cq git history` — read a range's log, one commit's show, or a diff, with a fixed argv. The
reviewer's `Bash(git diff:*)` prefix admitted `--output=<path>`, which writes a file; this verb has
no such option, refuses a revision that starts with `-`, and runs with `--no-ext-diff
--no-textconv` under `audit._inert_env`. Read-only: stdout is the git output, nothing is written.
`--name-only` is read with `-z`: `paths` carries each path as it is on disk (`path_text`), and
`output` one path per line, a name with a line break in git's quoted form."""
from __future__ import annotations

import os

from quenching.common.git import _git_run, path_text, quote_path
from quenching.common.output import FINDINGS, emit, refuse
from quenching.git.audit import SAFE, _inert_env

_PLAIN = ("--no-color", "--no-ext-diff", "--no-textconv")
# The shape the MCP surface splits (`mcp/shorten.py`), whatever the user's config says.
_SHAPED = ("--src-prefix=a/", "--dst-prefix=b/", "--submodule=short", "--no-relative")
_SHOWN = ("--pretty=medium", "--no-abbrev-commit")


def cmd_history(args) -> int:
    cwd = os.getcwd()
    revs = list(args.revs)
    bad = [r for r in revs if not r or r.startswith("-")]
    if bad:
        return refuse({"code": "git-history-bad-rev",
                       "message": f"a revision may not start with '-': {bad[0]!r}"}, args.json)
    if args.kind == "diff" and len(revs) not in (1, 2):
        return refuse({"code": "git-history-arity", "message": "diff takes one or two revisions"},
                      args.json)
    if args.kind == "show" and len(revs) != 1:
        return refuse({"code": "git-history-arity", "message": "show takes exactly one revision"},
                      args.json)
    if args.kind == "log" and not revs:
        return refuse({"code": "git-history-arity", "message": "log takes at least one revision"},
                      args.json)
    name_only = getattr(args, "name_only", False)
    errors: list[dict] = []
    env = _inert_env(cwd, errors)
    if args.kind == "log":
        shape = ["--format=", "--name-only", "-z"] if name_only else ["--stat"]
        argv = ["log", *_PLAIN, f"--max-count={args.max_count}", *shape, *revs]
    elif args.kind == "show":
        # `^{commit}` peels an annotated tag, whose own header would be read as a path.
        shape = ["--format=", "--name-only", "-z"] if name_only else ["--stat", "--patch"]
        argv = ["show", *_PLAIN, *_SHAPED, *_SHOWN, *shape, *([f"{revs[0]}^{{commit}}"] if name_only else revs)]
    else:
        argv = ["diff", *_PLAIN, *_SHAPED, *(["--name-only", "-z"] if name_only else []), *revs]
    argv += ["--", *args.path]
    code, out, err = _git_run(cwd, *SAFE, *argv, env=env, raw=True)
    if code == 0 and not name_only:
        # Only `\r\n` reads as a line break: a lone `\r` turned into one would start a line, and a
        # `diff --git` inside a file would be cut as a file of its own (`mcp/shorten.py`).
        out = out.encode("utf-8", "surrogateescape").decode("utf-8", "replace").replace("\r\n", "\n")
    if code != 0:
        emit(args.json, {"ok": False, "code": code, "message": err.strip()},
             f"error: {err.strip()}")
        return FINDINGS
    names = [p for p in out.split("\0") if p] if name_only else []
    if name_only:
        out = "".join((path_text(p) if p.splitlines() == [p] else quote_path(p)) + "\n" for p in names)
    payload = {"ok": True, "kind": args.kind, "output": out}
    if name_only:
        payload["paths"] = sorted({path_text(p) for p in names})
    emit(args.json, payload, out.rstrip("\n"))
    return 0
