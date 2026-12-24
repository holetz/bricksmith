"""`cq git stale` — branches already merged into the base or whose upstream is gone, and
worktrees git still registers whose directory no longer exists. A REPORT only: nothing here
deletes a branch or removes a worktree — task 4.6's `cleanup` command acts on this list, on
the human's own confirmation, the same split every other destructive step in this plugin
keeps between "what is true" and "what to do about it"."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess

from quenching.common.config import (azure_repository, declared_alias_provider, detect_provider,
                                     load_config)
from quenching.common.git import _git, _git_run, real_git_path
from quenching.common.output import emit
from quenching.common.remote import without_credentials
from quenching.common.tools import spawn_argv
from quenching.git.audit import _reflog
from quenching.git.base import branch_flow
from quenching.git import liveness
from quenching.git.ignored import classify, declared_regenerable, ignored_entries
from quenching.common.slot_paths import inside_dir
from quenching.git.slots import harness_kind, has_own_work, is_outside_pool, migrate_hint
from quenching.common.worktree_list import worktree_list
from quenching.session.worktrees import worktree_branch as _worktree_branch
from quenching.session.worktrees import worktree_gitdir as _worktree_gitdir

UNREGISTERED_WORKTREES_KEY = "unregisteredWorktrees"
DATE_SOURCE = "git show -s --format=%cI <tip> (committer date of the observed tip)"


def entry_id(kind: str, identity: str) -> str:
    """A stable identity: derived from the kind and the exact ref or canonical path only."""
    digest = hashlib.sha256(f"{kind}\0{identity}".encode("utf-8")).hexdigest()[:12]
    return f"{kind}:{digest}"


def _merged_branches(cwd: str, base: str, protected: set[str]) -> set[str]:
    out = _git(cwd, "for-each-ref", "--format=%(refname:short)", "refs/heads", "--merged", base)
    return {b for b in out.splitlines() if b and b not in protected}


def _first_parent_chain(cwd: str, base: str) -> set[str]:
    """Every commit on the base's first-parent history: where a branch just cut from the base
    sits, and where a branch merged through a merge commit (its tip a second parent) does not."""
    return set(_git(cwd, "rev-list", "--first-parent", base).split())


def _has_own_commits(cwd: str, branch: str, chain: set[str]) -> bool:
    """A local branch carried work of its own: `slots.has_own_work`, the rule the slot reclaim
    and `promote`'s merge evidence apply (a commit, cherry-pick or revert in its reflog, so a
    branch only fast-forwarded to its base has none), or, with an empty or expired reflog, its
    tip is off the base's first-parent chain. A branch just cut is an ancestor of the base like a
    merged one, and only this evidence tells them apart."""
    ref = f"refs/heads/{branch}"
    tip = _git(cwd, "rev-parse", "--verify", "--quiet", ref).strip()
    if not tip:
        return False
    if _reflog(cwd, ref):
        return has_own_work(cwd, branch)
    return tip not in chain


def _gone_branches(cwd: str, protected: set[str]) -> set[str]:
    out = _git(cwd, "for-each-ref", "--format=%(refname:short)|%(upstream:track)", "refs/heads")
    gone = set()
    for line in out.splitlines():
        name, _, track = line.partition("|")
        if "[gone]" in track and name not in protected:
            gone.add(name)
    return gone


def _remote_base(cwd: str, base: str, remote: str) -> tuple[str | None, str]:
    """The fetched `<remote>/<base>` the second oracle measures against, and its state: `ok`,
    `unresolved` (the remote is configured but the tracking ref is absent, so nothing is provably
    merged into it) or `no-remote` (no such remote: the local base alone decides, as in
    `worktree retire`). Never fetches."""
    if remote not in _git(cwd, "remote").split():
        return None, "no-remote"
    ref = f"refs/remotes/{remote}/{base}"
    if not _git(cwd, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}").strip():
        return None, "unresolved"
    return f"{remote}/{base}", "ok"


def _merged_into(cwd: str, namespace: str, target: str) -> set[str]:
    out = _git(cwd, "for-each-ref", "--format=%(refname:short)", namespace, "--merged", target)
    return {r for r in out.splitlines() if r}


def _merged_remote_branches(cwd: str, base: str, protected: set[str],
                            remote: str = "origin", chain: set[str] | None = None,
                            remote_base: str | None = None,
                            remote_state: str | None = None) -> list[dict]:
    """Report fetched remote branches already reachable from ``base`` AND from `<remote>/<base>`
    that carried work of their own: the tip is off the base's first-parent chain, or the local
    branch of the same name has commits of its own (a local fast-forward pushed through the
    base). A remote-tracking reflog starts at a ref that already held the tip, so it proves
    nothing here. Without a fetched `<remote>/<base>` nothing is provably merged on the server,
    and nothing is listed.

    This is deliberately a read of remote-tracking refs. It does not fetch, prune local refs, or
    claim that the server has not changed since the last fetch; cleanup owns the later, confirmed
    delete of a selected server branch.
    """
    if remote_state is None:
        remote_base, remote_state = _remote_base(cwd, base, remote)
    if remote_state != "ok":
        return []
    if chain is None:
        chain = _first_parent_chain(cwd, base)
    prefix = f"{remote}/"
    on_server = _merged_into(cwd, f"refs/remotes/{remote}", remote_base)
    out = _git(cwd, "for-each-ref", "--format=%(refname:short)|%(objectname)",
               f"refs/remotes/{remote}", "--merged", base)
    branches = []
    for line in out.splitlines():
        ref, _, tip = line.partition("|")
        if not ref.startswith(prefix) or ref not in on_server:
            continue
        branch = ref[len(prefix):]
        if not branch or branch == "HEAD" or branch in protected:
            continue
        if tip in chain and not _has_own_commits(cwd, branch, chain):
            continue
        branches.append({"remote": remote, "branch": branch, "reasons": ["merged"]})
    return branches


def _orphan_worktrees(cwd: str) -> list[dict]:
    return [{"path": tree["path"], "branch": tree["branch"]} for tree in worktree_list(cwd)
            if not os.path.isdir(tree["path"])]


def _unregistered_worktrees(cwd: str) -> list[dict]:
    common = _git(cwd, "rev-parse", "--git-common-dir").strip()
    if not common:
        return []
    common = real_git_path(cwd, common)
    registered = {os.path.realpath(tree["path"]) for tree in worktree_list(cwd)}

    primary = os.path.dirname(common)
    found = []
    entries = []
    for folder in (os.path.dirname(primary), inside_dir(primary)):
        try:
            entries += sorted(os.scandir(folder), key=lambda entry: entry.name)
        except OSError:
            continue
    for entry in entries:
        if not entry.is_dir(follow_symlinks=False):
            continue
        path = os.path.realpath(entry.path)
        if path in registered:
            continue
        git_file = os.path.join(entry.path, ".git")
        if not os.path.isfile(git_file):
            continue
        gitdir = _worktree_gitdir(git_file)
        if not gitdir:
            continue
        try:
            belongs = os.path.commonpath((gitdir, common)) == common and gitdir != common
        except ValueError:
            belongs = False
        if belongs:
            found.append({"path": path, "branch": _worktree_branch(gitdir),
                          "size": _directory_size(path)})
    return found


def _directory_size(path: str) -> int | None:
    size = 0
    try:
        for root, directories, files in os.walk(path, followlinks=False):
            for name in [*directories, *files]:
                try:
                    entry = os.lstat(os.path.join(root, name))
                    size += (getattr(entry, "st_blocks", 0) * 512
                             or entry.st_size)
                except OSError:
                    continue
    except OSError:
        return None
    return size


def _checked_out_branches(cwd: str) -> set[str]:
    return {tree["branch"] for tree in worktree_list(cwd) if tree["branch"]}


def _open_pr_heads(cwd: str) -> set[str] | None:
    """Head branches of open PRs, or None when the lookup is unavailable (no `gh`/`az`, no
    host). An Azure DevOps origin is read with `az repos pr list`, any other with `gh`."""
    try:
        provider = detect_provider(cwd)[0] or declared_alias_provider(cwd)
    except Exception:  # an unreadable origin keeps the GitHub route
        provider = None
    if provider == "azure-boards":
        argv = ["az", "repos", "pr", "list", "--status=active", "--top=500",
                *azure_repository(cwd), "--output=json"]
        key = "sourceRefName"
    else:
        argv = ["gh", "pr", "list", "--state", "open", "--limit", "500", "--json", "headRefName"]
        key = "headRefName"
    try:
        done = subprocess.run(spawn_argv(argv), cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20)
        if done.returncode != 0:
            return None
        return {row[key].removeprefix("refs/heads/") for row in json.loads(done.stdout)}
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError,
            AttributeError):
        return None


def _local_branches(cwd: str) -> set[str]:
    out = _git(cwd, "for-each-ref", "--format=%(refname:short)", "refs/heads")
    return {b for b in out.splitlines() if b}


def _tip_date(cwd: str, tip: str | None, cache: dict) -> str | None:
    if not tip:
        return None
    if tip not in cache:
        out = _git(cwd, "show", "-s", "--format=%cI", tip).strip()
        cache[tip] = out or None
    return cache[tip]


def _free_lock(reason: str | None) -> bool:
    """Whether a lock reason is the pool's own; a free slot is warm, not held."""
    from quenching.git import slots as slot_pool
    return slot_pool.is_free_lock(reason)


def _assess_worktrees(cwd: str, base: str, open_prs: set[str] | None) -> list[dict]:
    """Assess each linked worktree whose directory exists. `eligible` is eligibility for a
    guarded removal, never evidence of inactivity: the owner confirms that separately."""
    registered = worktree_list(cwd)
    primary = registered[0]["path"] if registered else cwd
    here = os.path.realpath(_git(cwd, "rev-parse", "--show-toplevel").strip() or cwd)
    rules = declared_regenerable(load_config(cwd))
    assessed = []
    for index, row in enumerate(registered):
        path = row["path"]
        if index == 0 or not os.path.isdir(path):
            continue
        real = os.path.realpath(path)
        blockers = []
        if real == here:
            blockers.append("current-checkout")
        if row["locked"] is not None and not _free_lock(row["locked"]):
            blockers.append("locked")
        if row["branch"] == base:
            blockers.append("base-branch")
        if open_prs is None:
            blockers.append("pr-lookup-unavailable")
        elif row["branch"] and row["branch"] in open_prs:
            blockers.append("open-pr")
        tip = row["head"]
        if not tip or _git_run(cwd, "merge-base", "--is-ancestor", tip, base)[0] != 0:
            blockers.append("unmerged-head")
        code, status, _err = _git_run(path, "status", "--porcelain",
                                      "--untracked-files=normal")
        if code != 0:
            blockers.append("inspection-failed")
        else:
            lines = [line for line in status.splitlines() if line.strip()]
            if any(not line.startswith("?? ") for line in lines):
                blockers.append("tracked-changes")
            if any(line.startswith("?? ") for line in lines):
                blockers.append("untracked-files")
        ignored = {"regenerable": [], "unrecognized": []}
        entries = ignored_entries(path)
        if entries is None:
            if "inspection-failed" not in blockers:
                blockers.append("inspection-failed")
        else:
            regenerable, unrecognized = classify(path, entries, rules)
            ignored = {"regenerable": regenerable, "unrecognized": unrecognized}
            if unrecognized:
                blockers.append("ignored-content-unrecognized")
        assessed.append({"path": real, "branch": row["branch"], "detached": row["branch"] is None,
                         "tip": tip, "eligible": not blockers, "blockers": blockers,
                         "ignored": ignored, "outsidePool": is_outside_pool(primary, path),
                         "harness": harness_kind(real)})
    return _keep_the_slot_floor(cwd, assessed)


def _assess_held_slots(cwd: str, base: str, remote: str) -> list[dict]:
    """Every held slot with the evidence that would let it go (`slots.reclaim_evidence`): the
    holder spec's phase is read in one batch from the spec backend."""
    from quenching.git import slots as slot_pool
    from quenching.specs import claims

    held = [s for s in slot_pool.survey(cwd)["slots"]
            if s["state"] == "held" and os.path.isdir(s["path"])]
    if not held:
        return []
    rules = declared_regenerable(load_config(cwd))
    specs = [(s["holder"] or {}).get("spec") or "" for s in held]
    phases = slot_pool.spec_phases(cwd, sorted({i for i in specs if i.isdigit()}))
    # The reservations are the ones `specs next` and `specs list` read: always `origin`, whatever
    # `--remote` the cleanup was given (that remote selects the branches, not the leases).
    snap = claims.snapshot(cwd)
    claimed = frozenset(i for i in snap["leases"] if (claims.reading(snap, i) or {}).get("live"))
    unreadable = frozenset(snap.get("unreadable", ()))
    assessed = []
    for slot, spec in zip(held, specs):
        row = slot_pool.reclaim_evidence(cwd, slot, remote, base, rules, phases.get(spec), claimed,
                                         snap["available"] and spec not in unreadable)
        row["session"] = (slot["holder"] or {}).get("session")
        # Judged here, not in the evidence: `reconcile` shares that and frees a merged spec's
        # slot while the session that built it is still running.
        if slot_pool.holder_state(slot["holder"]) == liveness.LIVE:
            row.update(eligible=False, blockers=[*row["blockers"], "holder-live"])
        assessed.append(row)
    return assessed


def _keep_the_slot_floor(cwd: str, assessed: list[dict]) -> list[dict]:
    """A free slot is warm on purpose: the lowest-numbered `shared.worktreeSlots.min` of them are
    preserved (`slot-floor`); only the free slots above the floor are removal candidates."""
    from quenching.git import slots as slot_pool

    view = slot_pool.survey(cwd)
    numbers = {os.path.realpath(s["path"]): s["n"] for s in view["slots"]}
    floor = slot_pool.limits(view["primary"])["min"]
    free = sorted((w for w in assessed if w["path"] in numbers and w["eligible"]),
                  key=lambda w: numbers[w["path"]])
    for w in assessed:
        if w["path"] in numbers:
            w["slot"] = numbers[w["path"]]
    for w in free[:floor]:
        w["eligible"] = False
        w["blockers"].append("slot-floor")
    return assessed


def _manifest(cwd: str, remote: str, report: dict, worktrees: list[dict],
              reclaims: list[dict]) -> list[dict]:
    cache: dict = {}
    entries = []

    def add(kind, identity, scope, ref, tip, status, reasons, argv, cq, recommended):
        entry = {
            "id": entry_id(kind, identity), "kind": kind, "scope": scope, "ref": ref,
            "tip": tip, "tipDate": _tip_date(cwd, tip, cache),
            "dateSource": DATE_SOURCE if tip else None, "status": status,
            "reasons": reasons, "action": {"argv": argv, "cq": cq} if argv else None,
            "recommended": recommended}
        entries.append(entry)
        return entry

    lookup_ok = report["prLookup"] == "ok"

    def tips(ref: str) -> str | None:
        return _git(cwd, "rev-parse", "--verify", "--quiet", ref).strip() or None

    for b in report["staleBranches"]:
        tip = tips(f"refs/heads/{b['branch']}")
        add("branch", b["branch"], "local", b["branch"], tip, "candidate", b["reasons"],
            ["git", "branch", "-d", "--", b["branch"]],
            ["cq", "git", "prune", "--branch", b["branch"], "--expect-tip", tip or ""],
            lookup_ok and tip is not None)
    for b in report["keptBranches"]:
        add("branch", b["branch"], "local", b["branch"], tips(f"refs/heads/{b['branch']}"),
            "preserved", b["reasons"], None, None, False)
    for b in report["remoteBranches"]:
        tip = tips(f"refs/remotes/{remote}/{b['branch']}")
        add("remote-branch", f"{remote}/{b['branch']}", "remote", f"{remote}/{b['branch']}",
            tip, "candidate", b["reasons"],
            ["git", "push", remote, "--delete", b["branch"]],
            ["cq", "git", "prune", "--remote-branch", b["branch"], "--remote", remote,
             "--expect-tip", tip or ""], lookup_ok and tip is not None)
    held = {os.path.realpath(r["path"]) for r in reclaims}
    for w in worktrees:
        if w["path"] in held:
            continue
        ok = w["eligible"]
        entry = add("worktree", w["path"], "local", w["path"], w["tip"],
                    "candidate" if ok else "preserved",
                    (["merged-clean"] + (["slot-above-floor"] if "slot" in w else [])) if ok
                    else w["blockers"],
                    ["git", "worktree", "remove", "--", w["path"]] if ok else None,
                    ["cq", "git", "prune", "--worktree", w["path"], "--expect-tip", w["tip"] or "",
                     "--confirm-inactive"] if ok else None, ok)
        entry["ignored"] = w["ignored"]
        entry["outsidePool"] = w["outsidePool"]
        entry["harness"] = w["harness"]
    for r in reclaims:
        ok, path = r["eligible"], os.path.realpath(r["path"])
        entry = add("slot", path, "local", path, r["head"], "candidate" if ok else "preserved",
                    ([_holder_reason(r)] if ok else r["blockers"]),
                    ["cq", "git", "worktree", "release", "--path", path, "--base",
                     report["base"], "--remote", remote] if ok else None,
                    ["cq", "git", "prune", "--slot", path, "--expect-tip", r["head"] or "",
                     "--confirm-inactive"] if ok else None, ok)
        entry.update(slot=r["slot"], spec=r["spec"], branch=r["branch"], session=r["session"],
                     ignored=r["ignored"])
    for w in report["orphanWorktrees"]:
        add("orphan-worktree", w["path"], "local", w["path"], None, "candidate",
            ["directory-missing"], ["git", "worktree", "remove", "--", w["path"]],
            ["cq", "git", "prune", "--worktree", w["path"]], False)
    return entries


def _holder_reason(r: dict) -> str:
    """`archived-holder` only when the holder's spec is in `archive`; a parked spec whose slot has no
    commit of its own is a candidate too, and the report must not call it archived."""
    return "archived-holder" if r.get("phase") == "archive" else "parked-holder"


def _groups(entries: list[dict]) -> list[dict]:
    """Homogeneous candidates by scope, kind, reasons and date provenance; each group lists the
    immutable ids it covers, so a group never resolves to a target discovered later."""
    groups: dict[tuple, dict] = {}
    for e in entries:
        if e["status"] != "candidate":
            continue
        key = (e["scope"], e["kind"], tuple(e["reasons"]), e["dateSource"])
        g = groups.setdefault(key, {"scope": e["scope"], "kind": e["kind"],
                                    "reasons": e["reasons"], "dateSource": e["dateSource"],
                                    "ids": [], "oldest": None, "newest": None,
                                    "recommended": True})
        g["ids"].append(e["id"])
        if e["tipDate"]:
            g["oldest"] = min(filter(None, (g["oldest"], e["tipDate"])))
            g["newest"] = max(filter(None, (g["newest"], e["tipDate"])))
        g["recommended"] = g["recommended"] and e["recommended"]
    return list(groups.values())


def stale_report(cwd: str, remote: str = "origin") -> dict:
    """The report `cq git stale` prints, and the one `cq git prune` re-reads before it acts."""
    flow = branch_flow(cwd)
    base = flow["base"]
    current = _git(cwd, "branch", "--show-current").strip()
    # `base` and the primary are permanent by convention, not "safe to delete just because the
    # tip is an ancestor of base" — under the integration flow the primary is behind the base
    # between promotes, so it always reads as merged. `current` is excluded because you cannot delete the branch you are
    # standing on; cleanup (task 4.6) re-checks that at delete time regardless, this list is
    # a report, not a promise nothing else changed since.
    protected = {base, flow["releaseBranch"], current}

    # `merged` is an ancestor of the base that carried work of its own; `gone` only adds to it,
    # because `prune` deletes with `branch -d`, which refuses a branch the base does not hold.
    chain = _first_parent_chain(cwd, base)
    ancestors = _merged_branches(cwd, base, protected)
    # The second oracle: a branch is offered only when the fetched `<remote>/<base>` holds it
    # too, so nothing is deleted that is not provably merged on the server (spec 1721). A local
    # base behind the remote keeps the branch with `local-base-behind` instead of hiding it.
    remote_base, remote_state = _remote_base(cwd, base, remote)
    on_server = (_merged_branches(cwd, remote_base, protected) if remote_state == "ok"
                 else set())
    gone = _gone_branches(cwd, protected)
    # Guidance first: a branch that must stay is listed with the reason, never offered for
    # deletion. `open-pr` needs the host (`gh` or `az`); when it is unreachable the report says so.
    open_prs = _open_pr_heads(cwd)
    checked_out = _checked_out_branches(cwd)
    reasons: dict[str, set[str]] = {}
    kept: dict[str, set[str]] = {}
    for b in _local_branches(cwd) - protected:
        found = {"gone"} if b in gone else set()
        why = set()
        if open_prs and b in open_prs:
            why.add("open-pr")
        if b in checked_out:
            why.add("worktree")
        if b not in ancestors:
            why.add("local-base-behind" if b in on_server else "unmerged-commits")
        elif not _has_own_commits(cwd, b, chain):
            why.add("no-own-commits")
        elif remote_state == "unresolved":
            why.add("remote-base-unresolved")
        elif remote_state == "ok" and b not in on_server:
            why.add("not-in-remote-base")
        else:
            found.add("merged")
        if why:
            kept[b] = why | (found - {"merged"})
        elif found:
            reasons[b] = found
    branches = [{"branch": b, "reasons": sorted(r)} for b, r in sorted(reasons.items())]
    kept_branches = [{"branch": b, "reasons": sorted(r)} for b, r in sorted(kept.items())]
    remote_branches = _merged_remote_branches(cwd, base, protected, remote, chain,
                                              remote_base, remote_state)
    report = {"ok": True, "base": base, "remote": without_credentials(remote), "remoteBase": remote_base,
              "remoteBaseState": remote_state, "staleBranches": branches,
              "keptBranches": kept_branches,
              "prLookup": "ok" if open_prs is not None else "unavailable",
              "remoteBranches": remote_branches, "orphanWorktrees": _orphan_worktrees(cwd),
              UNREGISTERED_WORKTREES_KEY: _unregistered_worktrees(cwd)}
    worktrees = _assess_worktrees(cwd, base, open_prs)
    reclaims = _assess_held_slots(cwd, base, remote)
    manifest = _manifest(cwd, remote, report, worktrees, reclaims)
    report.update(worktrees=worktrees, heldSlots=reclaims, manifest=manifest,
                  groups=_groups(manifest))
    return report


# What only the full report carries: the assessed worktrees, the held-slot evidence, the complete
# manifest and its groups. They run to tens of thousands of characters, and the result a reader
# acts on (the stale and kept lists) sits in none of them.
FULL_ONLY = ("worktrees", "heldSlots", "manifest", "groups")


def _top_dirs(paths: list[str]) -> dict:
    """The regenerable paths as a count and the top-level entries that hold them, most paths first."""
    tops: dict[str, int] = {}
    for p in paths:
        norm = p.replace("\\", "/")
        head = norm.strip("/").split("/", 1)[0]
        top = head + "/" if "/" in norm.strip("/") or norm.endswith("/") else head
        tops[top] = tops.get(top, 0) + 1
    ordered = sorted(tops.items(), key=lambda kv: (-kv[1], kv[0]))
    return {"count": len(paths), "top": [{"path": k, "count": v} for k, v in ordered]}


# The `--full` emission must fit the MCP guard (`mcp/server.py` MAX_CHARS, 60 000, counted on compact JSON);
# 50 000 leaves 10 000 of room for the repository's growth in branches and slots.
COMPACT_BUDGET = 50_000
# Only these rows may be cut: a worktree or slot row carries the blockers and the unrecognized
# ignored paths, so it is never cut. Within them, preserved rows go before candidates.
CUTTABLE_KINDS = ("remote-branch", "branch")
# The three name lists fall after the preserved rows and before the candidate rows. The first two
# repeat candidate rows still in the manifest; `keptBranches` goes last, the only names left of
# the branches that stay.
CUTTABLE_LISTS = ("staleBranches", "remoteBranches", "keptBranches")


def _size(payload: dict) -> int:
    """The characters the MCP counts: compact JSON, no spaces."""
    return len(json.dumps(payload, ensure_ascii=False, separators=(",", ":")))


def _slim_entry(e: dict) -> dict:
    """One manifest row without the per-row repetition: the date provenance moves to the top level,
    and an empty or default field is omitted (absent means None, False or empty)."""
    row = {k: v for k, v in e.items() if k != "dateSource"}
    if "ignored" in row:
        ign = row["ignored"]
        slim = {}
        if ign["regenerable"]:
            slim["regenerable"] = _top_dirs(ign["regenerable"])
        if ign["unrecognized"]:
            slim["unrecognized"] = _top_dirs(ign["unrecognized"])
        if ign.get("workarea"):
            slim["workarea"] = ign["workarea"]
        row["ignored"] = slim
    for key in ("harness", "outsidePool", "action"):
        if not row.get(key):
            row.pop(key, None)
    return row


def _shed(out: dict, rows: list[dict], at: list[int] | range, declare) -> None:
    """Pop the rows of `rows` at the ascending positions `at`, last first, until `out` fits. Each
    pass pops what covers the measured excess and measures again, because `declare` grows the
    payload; it never pops a row that cutting one by one would have kept."""
    at = list(at)
    while at and (excess := _size(out) - COMPACT_BUDGET) > 0:
        while at and excess > 0:
            row = rows.pop(at.pop())
            excess -= _size(row) + 1
            declare(row)


def _compact(report: dict) -> dict:
    """The `--full` emission: the regenerable content grouped, `ignored` once on the manifest entry,
    the date provenance once, and the whole under `COMPACT_BUDGET`. `stale_report` stays complete,
    because `prune` decides on it. Over budget, the informative fields go first (each action's `argv`,
    `heldSlots`, `worktrees`, `groups`), then the preserved branch rows from the end of the
    manifest (`preservedCut` counts them by kind and by block reason), then the rows of
    `CUTTABLE_LISTS` (`listsCut` counts them by list), and only then the candidate branch rows
    (`candidatesCut` counts them by kind); `omitted`, `manifestMissing` and `manifestComplete` say what
    is not there, so a cut manifest is never read as complete. The candidate branch row with
    the shortest text always stays, so a repeated cleanup always advances. Worktree and slot rows,
    `workarea` and blockers are never cut, and `unrecognized` is grouped like `regenerable`. `overBudget: true` means nothing else
    may fall and the payload still passes the budget; the cuts above were made and are declared, and
    the payload is reordered by `_act_first`."""
    out = dict(report)
    for key in ("worktrees", "heldSlots"):
        out[key] = [{k: v for k, v in row.items() if k != "ignored"} for row in report[key]]
    out["groups"] = [{k: v for k, v in g.items() if k != "dateSource"} for g in report["groups"]]
    out["dateSource"] = DATE_SOURCE
    out["manifest"] = [_slim_entry(e) for e in report["manifest"]]
    out["manifestMissing"], out["manifestComplete"], omitted = 0, True, []
    out["overBudget"] = False  # the key is part of the payload the budget measures
    if _size(out) > COMPACT_BUDGET:
        for e in out["manifest"]:
            if e.get("action"):
                e["action"] = {"cq": e["action"]["cq"]}
        omitted.append("action.argv")
    for key in ("heldSlots", "worktrees", "groups"):
        if _size(out) > COMPACT_BUDGET:
            out[key] = []
            omitted.append(key)
    out["omitted"] = omitted
    rows = out["manifest"]
    # Preserved branch rows fall first: cleanup only reports them, so their blockers are kept as a
    # count per reason. A candidate falls only once no preserved row and no list is left.
    # Each summary joins the payload at its first cut, so its own size counts.
    cut = {"count": 0, "kinds": {}, "reasons": {}}
    candidates_cut = {"count": 0, "kinds": {}}

    def cuttable(status: str) -> list[int]:
        return [i for i, e in enumerate(rows)
                if e["kind"] in CUTTABLE_KINDS and e["status"] == status]

    def declare(summary: dict, key: str, row: dict) -> None:
        out["manifestMissing"] += 1
        out["manifestComplete"] = False
        out[key] = summary
        summary["count"] += 1
        summary["kinds"][row["kind"]] = summary["kinds"].get(row["kind"], 0) + 1

    def preserved_out(row: dict) -> None:
        declare(cut, "preservedCut", row)
        for why in row["reasons"]:
            cut["reasons"][why] = cut["reasons"].get(why, 0) + 1

    def candidate_out(row: dict) -> None:
        declare(candidates_cut, "candidatesCut", row)

    _shed(out, rows, cuttable("preserved"), preserved_out)
    for key in CUTTABLE_LISTS:
        out[key] = list(report.get(key, ()))

        def list_out(_row: dict, key: str = key) -> None:
            lists = out.setdefault("listsCut", {})
            lists[key] = lists.get(key, 0) + 1

        _shed(out, out[key], range(len(out[key])), list_out)
    candidates = cuttable("candidate")
    # One candidate always stays, the one with the shortest row, so a cleanup always has a target.
    spare = min(candidates, key=lambda i: _size(rows[i]), default=None)
    _shed(out, rows, [i for i in candidates if i != spare], candidate_out)
    out["overBudget"] = _size(out) > COMPACT_BUDGET
    return _act_first(out) if out["overBudget"] else out


def _act_first(out: dict) -> dict:
    """The same payload with what a reader acts on ahead of what cannot be cut: the counts and flags,
    then the manifest with its candidates first (branches before the rest), then the two worktree
    lists. The MCP guard keeps only the head of an over-long answer."""
    out["manifest"].sort(key=lambda e: (e["status"] != "candidate", e["kind"] not in CUTTABLE_KINDS))
    last = ("manifest", "orphanWorktrees", UNREGISTERED_WORKTREES_KEY)
    return {**{k: v for k, v in out.items() if k not in last}, **{k: out[k] for k in last if k in out}}


def _lean(report: dict) -> dict:
    """The default JSON: the result plus `counts` of what `--full` would add."""
    lean = {k: v for k, v in report.items() if k not in FULL_ONLY}
    lean["counts"] = {k: len(report[k]) for k in FULL_ONLY}
    lean["full"] = False
    return lean


def cmd_stale(args) -> int:
    report = stale_report(os.getcwd(), getattr(args, "remote", None) or "origin")
    if getattr(args, "full", False):
        report["full"] = True
    base, branches = report["base"], report["staleBranches"]
    remote_branches, worktrees = report["remoteBranches"], report["orphanWorktrees"]
    unregistered_worktrees = report[UNREGISTERED_WORKTREES_KEY]

    lines = [f"base: {base}",
             f"remote base: {report['remoteBase'] or '-'} ({report['remoteBaseState']})"]
    lines.append("stale branches:" if branches else "stale branches: none")
    for b in branches:
        lines.append(f"  {b['branch']} ({', '.join(b['reasons'])})")
    kept_rows = report["keptBranches"]
    lines.append("kept branches (not removable):" if kept_rows else "kept branches: none")
    for b in kept_rows:
        lines.append(f"  {b['branch']} ({', '.join(b['reasons'])})")
    lines.append("stale remote branches:" if remote_branches else "stale remote branches: none")
    for b in remote_branches:
        lines.append(f"  {b['remote']}/{b['branch']} ({', '.join(b['reasons'])})")
    lines.append("orphan worktrees:" if worktrees else "orphan worktrees: none")
    for w in worktrees:
        lines.append(f"  {w['path']} ({w['branch'] or 'detached'})")
    lines.append("assessed worktrees:" if report["worktrees"] else "assessed worktrees: none")
    for w in report["worktrees"]:
        state = "candidate" if w["eligible"] else "kept: " + ", ".join(w["blockers"])
        mark = ((", outside-pool" + (f": {w['harness']}" if w["harness"] else ""))
                if w["outsidePool"] else "")
        lines.append(f"  {w['path']} ({w['branch'] or 'detached'}, {state}{mark})")
        if w["harness"] == "opencode" and not w["eligible"]:
            lines.append(f"    migrate: {migrate_hint(w['path'])}")
        for classification in ("regenerable", "unrecognized"):
            paths = w["ignored"][classification]
            if paths:
                grouped = _top_dirs(paths)
                tops = ", ".join(f"{t['path']} ({t['count']})" for t in grouped["top"])
                lines.append(f"    ignored.{classification}: {grouped['count']} paths: {tops}")
    held = report["heldSlots"]
    lines.append("held slots:" if held else "held slots: none")
    for r in held:
        state = "reclaimable" if r["eligible"] else "kept: " + ", ".join(r["blockers"])
        lines.append(f"  slot {r['slot']} {r['path']} (spec {r['spec'] or '-'}, {state})")
    lines.append("unregistered worktrees (repository siblings):"
                 if unregistered_worktrees
                 else "unregistered worktrees (repository siblings): none")
    for w in unregistered_worktrees:
        branch = w["branch"] or "detached"
        size = f"{w['size']} bytes" if w["size"] is not None else "size unavailable"
        lines.append(f"  {w['path']} ({branch}, {size})")

    emit(args.json, _compact(report) if getattr(args, "full", False) else _lean(report),
         "\n".join(lines))
    return 0
