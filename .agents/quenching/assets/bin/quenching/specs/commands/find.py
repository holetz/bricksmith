"""`find` — the reverse direction `list`/`status` never answered: given a branch name, a commit
sha, or a PR number/URL, which spec owns it.

Exact match only, against what the front already records — `branch.work`, `pr`/`merge.pr`, and
each task's `commit:` and `subject:`. No new field, no index: the scan is the same `list_specs` +
`read_spec` walk `cmd_list` already pays for. A semantic subject (`feat(git): 1.1 …`) names no spec,
so a commit is matched by its recorded sha, then by the branch that brought it, and by its subject
alone only when that settles it; otherwise the candidates are named and none is picked.
`find_match` and `match_commit` are the pure half — one backend in, the match out — so they are
testable against `MemoryBackend` without a git repository or `open_backend`'s config resolution.
"""
from __future__ import annotations

import os
import re
from typing import Any, Callable

from quenching.common.git import _git
from quenching.common.workref import branch_spec, merged_spec
from quenching.specs.backends import open_backend
from quenching.specs.backends.base import SpecBackend
from quenching.specs.commands.output import Emitter, display_locator
from quenching.specs.parse.records import record_of, unreadable_record

PR_NUMBER_RE = re.compile(r"(\d+)\s*$")


def _pr_number(value: object) -> str | None:
    """A PR flag's value, or a recorded `pr`/`merge.pr` field, may be a bare number or a full
    URL — normalise both to the trailing digits, the one form every backend agrees on."""
    m = PR_NUMBER_RE.search(str(value or "").strip())
    return m.group(1) if m else None


def _commit_subject(sha: str) -> str | None:
    """The subject line of the commit `sha` names, read straight from git. `None` when the
    sha does not resolve — never invented, never cached.

    Runs from `os.getcwd()`, never the specs `root`: under `github`/`azure-boards` that root
    names a workspace that may not exist as a real directory at all, and git facts come from
    the checkout the process is actually standing in — the same resolution `cq specs release`
    already uses for the same reason."""
    return _git(os.getcwd(), "show", "-s", "--format=%s", sha.strip()).strip() or None


def _commit_owners(sha: str) -> set[str]:
    """The specs whose branch brought `sha`: the merges that carried it in from another parent, else
    the live branches holding it, unless a branch that is no spec's holds it too (then every branch
    cut later does)."""
    cwd = os.getcwd()
    held, owners = {sha}, set()
    for line in _git(cwd, "log", "--topo-order", "--reverse", "--ancestry-path",
                     "--format=%H%x1f%P%x1f%s", "HEAD", "--branches", "--remotes",
                     f"^{sha}", "--").splitlines():
        child, parents, subject = line.split("\x1f", 2)
        held.add(child)
        first, *others = parents.split()
        if first not in held and held.intersection(others):
            owners.add(merged_spec(subject))
    if owners - {None}:
        return owners - {None}
    refs = _git(cwd, "for-each-ref", "--contains", sha, "--format=%(refname)",
                "refs/heads", "refs/remotes").split()
    live = {branch_spec(re.sub(r"^refs/(?:heads|remotes/[^/]+)/", "", ref))
            for ref in refs if not ref.endswith("/HEAD")}
    return set() if None in live else live


def match_commit(backend: SpecBackend, sha: str, subject: str,
                 owners: Callable[[], set[str]] = set) -> tuple[dict[str, Any] | None, list]:
    """`(the spec of a commit, or None, the candidates when it stays ambiguous)`. `owners` answers the
    specs whose branch brought it, and is asked only when no record settles it."""
    by_sha, by_subject = [], []
    for descriptor in backend.list_specs():
        info, err = backend.read_spec(descriptor["id"])
        if err or info is None:
            continue
        tasks = info["tasks"]
        if any(len(t.get("commit") or "") >= 7 and sha.startswith(t["commit"]) for t in tasks):
            by_sha.append(info)
        if any(t.get("subject") == subject for t in tasks):
            by_subject.append(info)
    if len(by_sha) == 1:
        return by_sha[0], []
    found = by_sha or by_subject
    if len(found) == 1 and branch_spec(subject.partition(": ")[0]):
        return found[0], []
    brought = owners()
    named = [info for info in found if str(info["id"]) in brought]
    if len(named) == 1:
        return named[0], []
    if len(brought) == 1 and not by_sha:
        info, err = backend.read_spec(int(next(iter(brought))))
        if info is not None and not err:
            return info, []
    # Another commit recorded under this same subject: the only candidate, and still not a proof.
    if len(found) == 1 and not any(t.get("commit") for t in found[0]["tasks"]
                                   if t.get("subject") == subject):
        return found[0], []
    return None, [info["id"] for info in found]


def find_match(backend: SpecBackend, *, branch: str | None = None, pr: str | None = None,
               unreadable: list | None = None) -> dict[str, Any] | None:
    """The first spec whose records match one of the two criteria, or `None`.

    `pr` is already normalised to bare digits by the caller, so this stays pure over whatever a
    backend hands back. `unreadable` collects the ids whose record the
    criterion asks for cannot be read: they may be the owner, so a miss is not proof of none."""
    for descriptor in backend.list_specs():
        info, err = backend.read_spec(descriptor["id"])
        if err or info is None:
            continue
        rec_branch, rec_pr, rec_merge = (record_of(info, k) for k in ("branch", "pr", "merge"))
        asked = (("branch",) if branch else ()) + (("pr", "merge") if pr else ())
        if unreadable is not None and any(unreadable_record(info, k) is not None for k in asked):
            unreadable.append(info["id"])

        # `work == base` is a spec built in place, not a branch that identifies it — every
        # such spec records the same base, so matching it would hand back an arbitrary one of
        # them as if it owned the ref (`git.md` §Where a branch comes from).
        if (branch and rec_branch.get("work") == branch
                and rec_branch.get("work") != rec_branch.get("base")):
            return {"info": info, "matchedBy": "branch"}
        if pr and pr in (_pr_number(rec_pr.get("number")), _pr_number(rec_pr.get("url")),
                        _pr_number(rec_merge.get("pr"))):
            return {"info": info, "matchedBy": "pr"}
    return None


def cmd_find(args, root: str, out: Emitter) -> int:
    if not (args.branch or args.commit or args.pr):
        out.emit(args.json, {"ok": False, "code": "sp-find-no-criterion",
                             "message": "pass --branch, --commit or --pr"},
                 "error: pass --branch, --commit or --pr")
        return 2

    backend, err = open_backend(root)
    if err:
        return out.emit_err(args.json, err)

    commit_subject = None
    if args.commit:
        commit_subject = _commit_subject(args.commit)
        if commit_subject is None:
            out.emit(args.json,
                     {"ok": False, "code": "sp-find-no-such-commit", "commit": args.commit,
                      "message": f"'{args.commit}' does not resolve to a commit here"},
                     f"error: '{args.commit}' does not resolve to a commit here")
            return 1

    unreadable: list = []
    hit = find_match(backend, unreadable=unreadable, branch=args.branch,
                     pr=_pr_number(args.pr) if args.pr else None)
    if not hit and commit_subject is not None:
        sha = _git(os.getcwd(), "rev-parse", "--verify", f"{args.commit.strip()}^{{commit}}").strip()
        info, candidates = match_commit(backend, sha, commit_subject, lambda: _commit_owners(sha))
        if candidates:
            message = (f"'{args.commit}' may belong to spec {' or '.join(map(str, candidates))}: the "
                       "subject is recorded there, and neither a recorded sha nor the branch that "
                       "brought the commit settles it")
            out.emit(args.json, {"ok": False, "code": "sp-find-ambiguous", "commit": args.commit,
                                 "candidates": candidates, "message": message}, message)
            return 1
        hit = {"info": info, "matchedBy": "commit"} if info else None

    if hit:
        info = hit["info"]
        out.emit(args.json,
                 {"ok": True, "id": info["id"], "matchedBy": hit["matchedBy"],
                  "path": display_locator(info["path"], root)},
                 f"{info['id']} — matched by {hit['matchedBy']}")
        return 0

    criterion = args.branch or args.commit or args.pr
    message = f"no spec matches {criterion!r}" + (
        f"; a record of {', '.join(map(str, unreadable))} cannot be read, so it may be the owner"
        if unreadable else "")
    out.emit(args.json, {"ok": False, "code": "sp-find-no-match", "criterion": criterion,
                         **({"unreadable": unreadable} if unreadable else {}),
                         "message": message}, message)
    return 1
