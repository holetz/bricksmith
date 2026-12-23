"""`cq git commit` — the one deterministic commit boundary of `/quenching-specs execute`.

Commits the index AS STAGED with the subject the caller passes: it never stages, never amends,
never passes `--no-verify`, so the repository's hooks run. The caller resolves the subject
(`.agents/quenching/references/git/commit.md` §Commit messages); this verb refuses a blank one rather than
derive a generic one, refuses an empty index, and reports the subject git actually recorded so the
caller can compare it with what it will write onto the spec task.

Exit 0 committed · 1 git refused the commit (a hook, a failing identity) with HEAD unchanged ·
2 refusal: a present `index.lock` (`git-index-lock`), blank subject, nothing staged or an unreadable
`--body-file`.

`--body-file <path>` adds a body (provenance, co-authors, an ADR reference) after a blank line; the
subject check stays: `subjectMatches` compares the recorded first line with the subject passed."""
from __future__ import annotations

import os
import subprocess
import time

from quenching.common.output import FINDINGS, OK, REFUSAL, emit, emit_err, refuse, shell_line
from quenching.common.remote import without_credentials


def _git(*argv: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *argv], capture_output=True, text=True, encoding="utf-8", errors="replace")


def _index_lock_refusal(as_json: bool) -> int | None:
    """A present `index.lock` refuses by name, before git's raw fatal; the verb never removes it."""
    lock = os.path.abspath(_git("rev-parse", "--git-path", "index.lock").stdout.strip() or ".git/index.lock")
    if not os.path.exists(lock):
        return None
    remove = shell_line(["del" if os.name == "nt" else "rm", lock])
    return refuse({"code": "git-index-lock", "lock": lock,
                   "ageSeconds": int(time.time() - os.path.getmtime(lock)), "remove": remove,
                   "message": "index.lock exists; remove it only when no git process runs in "
                              f"this worktree: {remove}"}, as_json)


def cmd_commit(args) -> int:
    locked = _index_lock_refusal(args.json)
    if locked is not None:
        return locked
    subject = (args.subject or "").strip()
    if not subject:
        return emit_err(args.json, {"message": "--subject is required and may not be blank",
                                    "exit": REFUSAL})
    if _git("diff", "--cached", "--quiet").returncode == 0:
        return emit_err(args.json, {"message": "nothing is staged; this verb commits the "
                                               "existing index and never stages",
                                    "exit": REFUSAL})
    message = subject
    if args.body_file:
        try:
            with open(args.body_file, encoding="utf-8") as handle:
                body = handle.read().strip()
        except (OSError, UnicodeDecodeError) as exc:
            return emit_err(args.json, {"message": f"--body-file is unreadable: {exc}",
                                        "exit": REFUSAL})
        if body:
            message = f"{subject}\n\n{body}"
    done = subprocess.run(["git", "commit", "-F", "-"], input=message + "\n", capture_output=True,
                          text=True, encoding="utf-8", errors="replace")
    if done.returncode != 0:
        detail = without_credentials(done.stderr or done.stdout).strip()
        return emit_err(args.json, {"message": f"git commit failed: {detail}",
                                    "exit": FINDINGS})
    sha = _git("rev-parse", "HEAD").stdout.strip()
    recorded = _git("log", "-1", "--format=%s").stdout.strip()
    emit(args.json, {"ok": True, "sha": sha, "subject": recorded,
                     "subjectMatches": recorded == subject},
         f"committed {sha[:7]} — {recorded}")
    return OK
