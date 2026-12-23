"""`cq git conventions --audit` — how many commits per author follow the declared subject
patterns (`shared.git.subjectPatterns`), over a window of time. Local `git log` only, a fixed argv
under the inert env of `cq git audit`; nothing is written and nothing leaves the machine.

A commit is adherent when `re.search` accepts its subject for at least one declared pattern — the
semantics of the shipped commit-msg hook. Merge commits are left out (`--no-merges`)."""
from __future__ import annotations

import os
import re

from quenching.common.config import config_name_for
from quenching.common.git import _git_run
from quenching.common.output import emit, refuse
from quenching.git.audit import SAFE, _inert_env

EXAMPLES = 3
SEP = "\x1f"
BOT_SUFFIX = "[bot]"


def _percent(adherent: int, total: int):
    return round(100 * adherent / total, 1) if total else None


def audit_subjects(rows: list[tuple[str, str]], patterns: list) -> dict:
    """Group `(author, subject)` rows by author and judge each subject against `patterns`."""
    by_author: dict[str, dict] = {}
    for author, subject in rows:
        entry = by_author.setdefault(author, {"author": author, "total": 0, "adherent": 0,
                                              "examples": []})
        entry["total"] += 1
        if any(p.search(subject) for p in patterns):
            entry["adherent"] += 1
        elif len(entry["examples"]) < EXAMPLES:
            entry["examples"].append(subject)
    groups = {"authors": [], "bots": []}
    for entry in sorted(by_author.values(), key=lambda e: (-e["total"], e["author"])):
        entry["percent"] = _percent(entry["adherent"], entry["total"])
        groups["bots" if entry["author"].endswith(BOT_SUFFIX) else "authors"].append(entry)
    return {**_summary(groups["authors"]), "authors": groups["authors"],
            "bots": {**_summary(groups["bots"]), "authors": groups["bots"]}}


def _summary(entries: list[dict]) -> dict:
    total = sum(e["total"] for e in entries)
    adherent = sum(e["adherent"] for e in entries)
    return {"total": total, "adherent": adherent, "percent": _percent(adherent, total)}


def run_audit(args, declared) -> int:
    cwd = os.getcwd()
    code = "git-conventions-audit"
    if not isinstance(declared, list) or not [p for p in declared if isinstance(p, str) and p]:
        return refuse({"code": f"{code}-no-patterns",
                       "message": "no `shared.git.subjectPatterns` declared: declare the regexes "
                                  f"a commit subject must match in `{config_name_for(cwd)}` "
                                  "(`shared.git.subjectPatterns`), then run the audit again"},
                      args.json)
    patterns = []
    for raw in declared:
        if not isinstance(raw, str) or not raw:
            continue
        try:
            patterns.append(re.compile(raw))
        except re.error as exc:
            return refuse({"code": f"{code}-bad-pattern",
                           "message": f"`shared.git.subjectPatterns` has an invalid regex "
                                      f"{raw!r}: {exc}"}, args.json)
    since = getattr(args, "since", None)
    ref = getattr(args, "ref", None) or "HEAD"
    for flag, value in (("--since", since), ("--ref", ref)):
        if value is not None and (not value.strip() or value.startswith("-")):
            return refuse({"code": f"{code}-bad-arg",
                           "message": f"{flag} may not be empty or start with '-': {value!r}"},
                          args.json)
    errors: list[dict] = []
    env = _inert_env(cwd, errors)
    rc, sha, err = _git_run(cwd, *SAFE, "rev-parse", "--verify", "--end-of-options",
                            f"{ref}^{{commit}}", env=env)
    if rc != 0:
        return refuse({"code": f"{code}-bad-arg",
                       "message": f"--ref {ref!r} is not a commit: {err.strip()}"}, args.json)
    argv = ["log", "--no-merges", "--no-color", f"--format=%an{SEP}%s"]
    if since:
        argv.append(f"--since={since}")
    argv += [sha.strip(), "--"]
    rc, out, err = _git_run(cwd, *SAFE, *argv, env=env)
    if rc != 0:
        return refuse({"code": f"{code}-bad-arg",
                       "message": f"git log refused the window: {err.strip()}"}, args.json)
    rows = []
    for line in out.splitlines():
        author, _, subject = line.partition(SEP)
        rows.append((author, subject))
    result = audit_subjects(rows, patterns)
    payload = {"ok": True, "since": since, "ref": ref, "patterns": [p.pattern for p in patterns],
               **result}
    lines = [f"conventions audit: {result['adherent']}/{result['total']} "
             f"({result['percent']}%) on {ref}" + (f" since {since}" if since else "")]
    for a in result["authors"]:
        lines.append(f"  {a['author']}: {a['adherent']}/{a['total']} ({a['percent']}%)")
        lines += [f"    off-pattern: {s}" for s in a["examples"]]
    bots = result["bots"]
    if bots["total"]:
        lines.append(f"bots (outside the average above): {bots['adherent']}/{bots['total']} "
                     f"({bots['percent']}%)")
        for a in bots["authors"]:
            lines.append(f"  {a['author']}: {a['adherent']}/{a['total']} ({a['percent']}%)")
    emit(args.json, payload, "\n".join(lines))
    return 0
