"""Whose checkout this is: the one rule every text that decides isolation reads, as
`cq git state`'s `isolation`.

A spec whose record names another branch is never own, wherever this checkout stands: `why` is
`record-elsewhere` when a ref of that branch is seen here, `record-unseen` when none is (it may be
on another machine or not fetched, so never "gone"). Otherwise, never own on the base, the release
branch or detached. With a spec, `own` when the record names this branch; or, with no record, when
the name or the `quenching-specs:` marking gives the id; or in a linked, non-slot worktree (the
harness's, or one the person made by hand) on a branch that is no spec's. Without a spec, `own` on
a branch of no spec: not marked, recorded by no live spec, and numbered for no spec of a readable
store. A git read that failed gives `own: false`; so does a store read with a spec. Without one, a
store that fails leaves the branch to decide and says so in `errors`, as information only when the
repository has no store at all.
"""
from __future__ import annotations

import os
import re

from quenching.common.config import GitFlowRefusal, find_repo_root
from quenching.common.git import _git_run
from quenching.common.worktree_list import worktree_list
from quenching.git.audit import SAFE, _error, _run
from quenching.git.base import branch_flow
from quenching.git.slots import is_slot_path
from quenching.git.slugs import LINE_RE
from quenching.specs.backends import open_backend
from quenching.specs.parse.records import record_of, unreadable_record

# The refusals of a repository that simply has no spec store.
_NO_STORE = ("sp-provider-unknown", "sp-git-no-remote")


# Wider than `workref.branch_spec`, which names work branches: `feature/12-x` or `fix/12` is
# still spec 12's, and taking it for a branch of no spec would adopt it.
_NAMED = re.compile(r"(?:^|/)(?!\d{4}-\d{2}-\d{2})(\d+)(?:-[^/]*)?$")


class _Unread(Exception):
    def __init__(self, why: str, read: tuple, code: int, message: str) -> None:
        super().__init__(message)
        self.why, self.entry = why, _error(read, code, message)


def _read(cwd: str, env: dict, why: str, *argv: str, missing: int | None = None) -> str:
    code, out = _run(cwd, *argv, env=env)
    if code != 0 and code != missing:
        raise _Unread(why, argv[:2], code, f"git {argv[0]} failed")
    return out if code == 0 else ""


def _ids(cwd: str, env: dict, branch: str) -> tuple[set[str], set[str]]:
    """The spec ids the branch's name gives, and those its marking does."""
    named = _NAMED.search(branch)
    text = _read(cwd, env, "marking-unreadable", "config", "--get",
                 f"branch.{branch}.description", missing=1)
    marked = {s.strip() for line in text.splitlines() if (m := LINE_RE.match(line))
              for s in m.group(1).split(",") if s.strip()}
    return ({named[1]} if named else set()), marked


class _NoStore(_Unread):
    pass


def _store_refs(cwd: str, backend) -> None:
    """Raise when a ref the git store reads exists but does not resolve: it answers such a ref
    with an empty listing."""
    refs = [ref for ref in (getattr(backend, "tracking_ref", None),
                            getattr(backend, "pending_ref", None)) if ref]
    if refs:
        code, _out, err = _git_run(cwd, *SAFE, "for-each-ref", *refs)
        if code != 0 or err.strip():
            raise ValueError(f"a store ref is broken: {err.strip() or code}")


def _records(cwd: str, branch: str) -> tuple[set[str], dict[str, dict]]:
    """Every spec id of the store, and `{id: branch record}` of the live ones."""
    try:
        backend, err = open_backend(find_repo_root(cwd))
        if err:
            kind = _NoStore if err.get("code") in _NO_STORE else _Unread
            raise kind("store-unreadable", ("specs", "read"), 1,
                       err.get("message", "the store does not open"))
        rows = backend.list_specs()
        unread = getattr(backend, "tip_unread", None) or getattr(backend, "pending_unread", None)
        if unread:
            raise ValueError(unread)
        _store_refs(cwd, backend)
        ids = [row["id"] for row in rows if row["phase"] != "archive"]
        infos = backend.read_specs(ids) if ids else {}
        found = {}
        for sid, info in infos.items():
            raw = unreadable_record(info, "branch") if info else ""
            if info is None or (raw and branch in raw):
                raise ValueError(f"spec {sid} cannot be read")
            found[str(sid)] = record_of(info, "branch")
        return {str(row["id"]) for row in rows}, found
    except _Unread:
        raise
    except Exception as exc:  # any store failure: the owner is unknown, never nobody
        raise _Unread("store-unreadable", ("specs", "read"), 1, str(exc)) from exc


def _linked(cwd: str, env: dict, top: str) -> bool:
    """Whether this is a linked worktree outside the slot pool."""
    lines = _read(cwd, env, "git-unreadable", "rev-parse", "--git-dir",
                  "--git-common-dir").splitlines()
    trees = worktree_list(cwd)
    if len(lines) != 2 or not trees:
        raise _Unread("git-unreadable", ("worktree", "list"), 1, "the worktrees cannot be listed")
    gitdir, common = (os.path.realpath(os.path.join(cwd, line)) for line in lines)
    return gitdir != common and not is_slot_path(trees[0]["path"], top)


def _off_work(cwd: str, branch: str | None) -> str | None:
    """Why `branch` can be nobody's work branch: detached, the base or the release branch."""
    if not branch:
        return "detached"
    try:
        flow = branch_flow(cwd)
    except GitFlowRefusal as exc:
        raise _Unread("flow-unreadable", ("git", "base"), 2, exc.err["message"]) from exc
    return {flow["releaseBranch"]: "release", flow["base"]: "base"}.get(branch)


def _unowned(cwd: str, env: dict, branch: str | None, errors: list[dict]) -> dict:
    """The answer with no spec."""
    off = _off_work(cwd, branch)
    if off:
        return {"own": False, "why": off}
    named, marked = _ids(cwd, env, branch)
    if marked:
        return {"own": False, "why": "other-spec"}
    try:
        ids, records = _records(cwd, branch)
    except _Unread as exc:
        errors.append({**exc.entry, **({"info": True} if isinstance(exc, _NoStore) else {})})
        return {"own": True, "why": "work-branch"}
    if named & ids or any(r.get("work") == branch for r in records.values()):
        return {"own": False, "why": "other-spec"}
    return {"own": True, "why": "work-branch"}


def _for_spec(cwd: str, env: dict, top: str, branch: str | None, spec: str) -> dict:
    records = _records(cwd, branch or "\0")[1]
    if spec not in records:
        raise _Unread("spec-unknown", ("specs", "read"), 1, f"no live spec {spec}")
    work = records[spec].get("work")
    # A legacy record of work done in place carries `work == base`: it names no branch of its own.
    if work and work != branch and work != records[spec].get("base"):
        seen = _read(cwd, env, "git-unreadable", "for-each-ref", "--format=%(refname)",
                     f"refs/heads/{work}", f"refs/remotes/*/{work}").strip()
        return {"own": False, "why": "record-elsewhere" if seen else "record-unseen",
                "work": work}
    off = _off_work(cwd, branch)
    if off:
        return {"own": False, "why": off}
    if work == branch:
        return {"own": True, "why": "record"}
    named, marked = _ids(cwd, env, branch)
    if spec in named | marked:
        return {"own": True, "why": "name" if spec in named else "marking"}
    if named | marked or any(r.get("work") == branch for r in records.values()):
        return {"own": False, "why": "other-spec"}
    linked = _linked(cwd, env, top)
    return {"own": linked, "why": "linked" if linked else "no-spec"}


def isolation(cwd: str, env: dict, top: str, branch: str | None, spec: str | None,
              errors: list[dict]) -> dict:
    """`{own, why}` for `spec` (or for no spec) on this checkout, `work` added when the spec's
    record names another branch."""
    if errors:
        return {"own": False, "why": "git-unreadable"}
    try:
        if spec is None:
            return _unowned(cwd, env, branch, errors)
        return _for_spec(cwd, env, top, branch, spec)
    except _Unread as exc:
        errors.append(exc.entry)
        return {"own": False, "why": exc.why}
