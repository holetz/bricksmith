"""The spec store is the quenching ref, so the archive waits for the merge. This verb
is the one post-merge close every caller runs: conclude resumed after the merge,
/quenching-git merge, the orchestrator after `cq git pr merge`, and reconciliation
at the open of execute, orchestrate and conclude.

It also deletes the build reservation (`refs/quenching/claims/<id>`) of every terminal spec —
archived, or carrying an `outcome` or `merge` record — by compare-and-swap with the sha it read, so
a lease re-acquired in between is never deleted. A spec whose merge is not proven keeps its
lease. Reading the leases never fails the reconcile.

Without `--write` each spec passes the same `promote` gates, in the same order, so the rows are
the ones `--write` answers; only what a write itself meets (a refused write, a slot that stays
held, a lease that moved) is left unsaid.
"""
from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import subprocess

from quenching.common.config import GitFlowRefusal
from quenching.common.remote import without_credentials
from quenching.specs.backends.base import stamp_refusal
from quenching.specs import claims
from quenching.specs.backends import open_backend
from quenching.specs.backends.base import BackendRefusal
from quenching.specs.commands import promote
from quenching.specs.commands.output import Emitter
from quenching.specs.parse.derive import derive_info
from quenching.specs.parse.epics import open_block, unblock_command
from quenching.specs.parse.fields import set_frontmatter_key
from quenching.specs.parse.records import (record_of, terminal, unreadable_evidence,
                                           unreadable_reason)
from quenching.specs.parse.sections import section_state


class _Rehearsal:
    """The store as `--write` would have left it so far: a spec the dry run would archive reads
    as archived `done`, so a composite or a lease judged after it gets the same answer."""

    def __init__(self, backend):
        self._backend = backend
        self._archived: dict[str, dict] = {}

    def __getattr__(self, name):
        return getattr(self._backend, name)

    def archive(self, info: dict) -> None:
        moved = {**{key: info[key] for key in ("id", "legacy", "path") if key in info},
                 "phase": "archive", "folder": "archive"}
        self._archived[str(info["id"])] = derive_info(
            moved, set_frontmatter_key(info["text"], "outcome", "done"))

    def read_specs(self, spec_ids: list) -> dict:
        got = self._backend.read_specs(spec_ids)
        return {key: self._archived.get(key, info) for key, info in got.items()}


def _release_slot(root: str, branch: dict, remote: str, spec: str) -> dict | None:
    """Give back the slot holding the archived spec's work branch, through `release` itself, so
    a dirty slot stays held and is reported. None when no slot holds it (a legacy worktree is
    conclude's `retire`)."""
    from quenching.git import slots

    try:
        view = slots.survey(root)
    except GitFlowRefusal as exc:
        return {"path": None, "released": False, "message": exc.err["message"]}
    held = [s for s in view["slots"] if s["branch"] == branch.get("work")]
    if not held:
        return None
    return _release_path(root, held[0]["path"], branch.get("base"), remote,
                         branch=branch.get("work"), spec=spec)


def _release_path(root: str, path: str, base: str | None, remote: str,
                  branch: str | None = None, spec: str | None = None) -> dict:
    """`slots.release` on one slot path, run from `root`, its JSON read back. `branch` and `spec`
    are what the slot must still hold: a slot another session took meanwhile is refused."""
    from quenching.git import slots

    ns = argparse.Namespace(json=True, path=path, branch=branch, base=base, remote=remote,
                            spec=spec)
    buf, cwd = io.StringIO(), os.getcwd()
    try:
        os.chdir(root)
        with contextlib.redirect_stdout(buf):
            slots.release(ns)
    except GitFlowRefusal as exc:  # no base to release at: said on the row, never raised
        return {"path": path, "released": False, "message": exc.err["message"]}
    finally:
        os.chdir(cwd)
    try:
        got = json.loads(buf.getvalue())
    except ValueError:
        got = {"released": False, "message": buf.getvalue().strip()}
    released = bool(got.get("released"))
    row = {"path": path, "released": released, "message": got.get("message", "")}
    if not released:
        row["message"] = row["message"] or "release answered without a reason"
        if got.get("code"):
            row["code"] = got["code"]
    return row


def _release_archived_holders(backend, root: str, remote: str, write: bool) -> dict:
    """`{released, kept}`: one row per held slot whose holder spec is already in `archive` — the spec
    archived before this run, so no row of the archive loop gave its slot back. Only a slot that
    `slots.reclaim_evidence` (the evidence `cq git stale` uses) finds eligible is released;
    `would-release` without `--write`, `released` once given back. A slot that stays held lands
    under `kept` with its blockers, never under `released`. `unreadable` says why git could not
    list the slots, when it could not."""
    from quenching.common.config import load_config
    from quenching.git import slots
    from quenching.git.ignored import declared_regenerable

    try:
        view = slots.survey(root)
    except GitFlowRefusal as exc:
        return {"released": [], "kept": [], "unreadable": exc.err["message"]}
    held = [s for s in view["slots"] if s["state"] == "held" and os.path.isdir(s["path"])]
    ids = sorted({h["spec"] for s in held if (h := s["holder"]) and h["spec"].isdigit()})
    if not ids:
        return {"released": [], "kept": []}
    try:
        infos = backend.read_specs(ids)
    except Exception:  # an unreadable holder is never taken for archived
        return {"released": [], "kept": []}
    rules = declared_regenerable(load_config(root))
    rows = []
    for slot in held:
        info = infos.get((slot["holder"] or {}).get("spec") or "")
        if not info or info.get("phase") != "archive":
            continue
        unreadable = unreadable_reason(info, "branch")
        if unreadable:
            rows.append({"path": slot["path"], "slot": slot["n"], "spec": str(info["id"]),
                         "action": "kept", "blockers": [unreadable]})
            continue
        base = record_of(info, "branch").get("base")
        if not base:
            try:
                base = slots._default_base(root, remote)
            except GitFlowRefusal as exc:
                rows.append({"path": slot["path"], "slot": slot["n"], "spec": str(info["id"]),
                             "action": "kept", "blockers": [exc.err["message"]]})
                continue
        evidence = slots.reclaim_evidence(root, slot, remote, base, rules, "archive",
                                          frozenset(), True)  # archive: claims are not consulted
        row = {"path": slot["path"], "slot": slot["n"], "spec": str(info["id"]),
               "action": "would-release", "blockers": evidence["blockers"]}
        if evidence["blockers"]:
            row["action"] = "kept"
        elif write:
            got = _release_path(root, slot["path"], base, remote, branch=slot["branch"],
                                spec=slot["holder"]["spec"])
            row["action"] = "released" if got["released"] else "kept"
            if not got["released"]:
                row["blockers"] = [got["message"] or "release refused"]
        rows.append(row)
    return {"released": [r for r in rows if r["action"] != "kept"],
            "kept": [r for r in rows if r["action"] == "kept"]}


def _release_terminal_claims(backend, root: str, remote: str, write: bool,
                             unproven: set[str]) -> dict:
    """`{available, released}`: one row per lease of a terminal spec — `would-release` without
    `--write`, `released`, or `kept` with the reason, which is also the row of a lease whose spec
    has a `merge` record that cannot be read, or is in `unproven`, the ids whose merge the
    records or the git do not prove. Git that cannot answer is `available: False`."""
    try:
        store = claims.Store(root, remote)
        heads = store.heads()
    except (claims.ClaimError, OSError, subprocess.SubprocessError):
        return {"available": False, "released": []}
    infos = backend.read_specs(sorted(heads)) if heads else {}
    rows = []
    for spec_id, sha in sorted(heads.items()):
        info = infos.get(spec_id)
        if not terminal(info):
            unreadable = unreadable_reason(info, "merge") if info else None
            if unreadable:
                rows.append({"spec": spec_id, "action": "kept", "why": unreadable})
            continue
        if spec_id in unproven:
            rows.append({"spec": spec_id, "action": "kept", "why": "its merge is not proven"})
            continue
        row = {"spec": spec_id, "action": "would-release", "why": ""}
        if write:
            try:
                moved = store.swap(spec_id, None, sha)
            except (claims.ClaimError, OSError, subprocess.SubprocessError) as e:
                row.update(action="kept", why=str(e))
            else:
                row["action"] = "released" if moved else "kept"
                row["why"] = "" if moved else "the lease moved since it was read"
        rows.append(row)
    return {"available": True, "scope": store.scope, "released": rows}


def _why(*parts: str) -> str:
    return "; ".join(p for p in parts if p)


def cmd_reconcile(args, root: str, out: Emitter) -> int:
    if args.write and (locked := stamp_refusal("the archived specs", "--write")):
        return out.emit_err(args.json, locked)
    backend, err = open_backend(root)
    if err:
        return out.emit_err(args.json, err)
    candidates = backend.list_specs("plans")
    # Descriptors do not carry branch records; use the backend's batched snapshot.
    infos = backend.read_specs([s["id"] for s in candidates])
    isolated = [info for info in infos.values() if info and promote.isolated(info)]
    remote = args.remote
    try:
        subprocess.run(["git", "fetch", "--quiet", remote], cwd=root,
                       capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
    except (OSError, subprocess.SubprocessError):
        pass
    # Whether an unreadable record's work merged is unknown: a row, never a silent skip.
    rows = [{"id": info["id"], "title": info["frontmatter"].get("title") or "",
             "work": record_of(info, "branch").get("work"), "reason": reason,
             "action": "needs-human", "why": _why(reason, promote.tasks_exit(info, backend, root))}
            for info in infos.values() if info and (reason := unreadable_evidence(info))]
    undecided = len(rows)
    unproven = {str(row["id"]) for row in rows}
    contradicted = short = 0
    store = backend if args.write else _Rehearsal(backend)
    for info in isolated:
        merged, reason = promote.merge_evidence(info, root, remote, fetch=False)
        if not merged:
            recorded = bool(promote.merge_strategy(info))
            if info["frontmatter"].get("merge"):  # one with no `strategy` gets no row below
                unproven.add(str(info["id"]))
            if ((recorded or isinstance(reason, promote.PrRefusal))
                    and not unreadable_evidence(info)):
                # Silence would strand a merge the git cannot recognise.
                contradicted += recorded
                short += not recorded
                unproven.add(str(info["id"]))
                rows.append({"id": info["id"], "title": info["frontmatter"].get("title") or "",
                             "work": record_of(info, "branch").get("work"), "reason": reason,
                             "action": "needs-human",
                             "why": _why(reason, promote.merge_exit(
                                 info, remote, promote.tasks_exit(info, store, root), reason))})
            continue
        fm = info["frontmatter"]
        row = {"id": info["id"], "title": fm.get("title") or "",
               "work": fm["branch"]["work"], "reason": reason,
               "action": "would-archive", "why": ""}
        blocked = open_block(info)
        unwritten = section_state(info["sections"], "Outcome") != "filled"
        if blocked is not None or unwritten:
            row.update(action="needs-human", why=_why(
                f"merged but blocked: {blocked} — once answered: `{unblock_command(info['id'])}`"
                if blocked is not None else "",
                "merged but ## Outcome is not written" if unwritten else "",
                promote.tasks_exit(info, store, root)))
        else:
            close_args = argparse.Namespace(json=True, spec=info["id"], to="archive",
                                            outcome="done", force=False,
                                            dry_run=not args.write, fetch=bool(args.write),
                                            remote=remote)
            buf = io.StringIO()
            try:
                with contextlib.redirect_stdout(buf):
                    code = promote.cmd_promote(close_args, root, Emitter(), backend=store)
                result = json.loads(buf.getvalue())
            except BackendRefusal as refusal:
                code, result = 2, refusal.err
            if code == 0 and not args.write:
                store.archive(info)
            elif code == 0:
                row["action"] = "archived"
                row["slot"] = _release_slot(root, fm["branch"], remote, str(info["id"]))
            else:
                # The provider went silent in between; `unmerged` says it beside the open tasks.
                if result.get("code") == "sp-not-merged" or result.get("unmerged"):
                    unproven.add(str(info["id"]))
                refusal = ("merged" if result.get("code") == "sp-open-tasks"  # it offers `--force`
                           else result["message"])
                row.update(action="needs-human",
                           why=_why(refusal, promote.tasks_exit(info, store, root)))
        rows.append(row)
    leases = _release_terminal_claims(store, root, remote, bool(args.write), unproven)
    archived_slots = _release_archived_holders(backend, root, remote, bool(args.write))
    payload = {"ok": True, "remote": without_credentials(remote), "write": bool(args.write),
               "count": len(rows), "specs": rows, "claims": leases, "slots": archived_slots}
    merged_rows = len(rows) - undecided - contradicted - short
    human = (f"reconcile — {merged_rows} merged spec(s) not archived" if merged_rows else
             "reconcile — nothing merged is left unarchived")
    if undecided:
        human += f"; {undecided} with a record that cannot be read"
    if contradicted:
        human += f"; {contradicted} with a merge record the git contradicts"
    if short:
        human += f"; {short} whose merged PR does not prove the work"
    for row in rows:
        human += (f"\n  {row['action']:<13} {row['id']}  {row['title']}  "
                  f"({row['why'] or row['reason']})")
        if slot := row.get("slot"):
            human += (f"\n    slot released: {slot['path']}" if slot["released"] else
                      f"\n    slot not released: {slot['message']}")
    for lease in leases["released"]:
        human += f"\n  {lease['action']:<13} claim {lease['spec']}" + \
            (f"  ({lease['why']})" if lease["why"] else "")
    for slot in archived_slots["released"] + archived_slots["kept"]:
        human += f"\n  {slot['action']:<13} slot {slot['slot']} of {slot['spec']}" + \
            (f"  ({', '.join(slot['blockers'])})" if slot["blockers"] else "")
    if archived_slots.get("unreadable"):
        human += f"\n  slots not read: {archived_slots['unreadable']}"
    out.emit(args.json, payload, human)
    return 0
