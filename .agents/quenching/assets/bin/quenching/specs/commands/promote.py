"""`promote` — the one remaining transition, `plans/` -> `archive/`."""
from __future__ import annotations

import re
import subprocess

from quenching.common.output import root_arg, shell_line
from quenching.common.remote import without_credentials
from quenching.specs.backends import open_backend
from quenching.specs.backends.base import BackendRefusal
from quenching.specs.commands import epic
from quenching.specs.commands.output import Emitter, read_one
from quenching.specs.commands.read import _next_phase
from quenching.specs.completeness import derive
from quenching.specs.parse import PHASES
from quenching.specs.parse.derive import derive_info
from quenching.specs.parse.edit import upsert_section
from quenching.specs.commands.epic import open_rows, pr_states
from quenching.specs.members import read_members
from quenching.specs.parse.epics import (is_declared_epic, open_block, parse_items,
                                         unblock_command)
from quenching.specs.parse.fields import drop_frontmatter_record, set_frontmatter_key
from quenching.specs.parse.records import (record_of, sweep_owed, terminal, unreadable_evidence,
                                           unreadable_reason)
from quenching.specs.parse.tasks import malformed_tasks_error
from quenching.specs.parse.text import body_after_frontmatter
from quenching.specs.parse.sections import duplicate_headings, gate_report, section_state
from quenching.specs.schema import OUTCOMES, RECORD_NONE_RE, canonical_headings


def isolated(info: dict) -> bool:
    """Whether the spec's `branch` record names a work ref distinct from its base."""
    rec = info["frontmatter"].get("branch")
    if not isinstance(rec, dict):
        return False
    work = str(rec.get("work") or "").strip()
    return bool(work) and work != str(rec.get("base") or "").strip()


def merge_strategy(info: dict) -> str:
    """The strategy the `merge` record names, empty when there is no such record."""
    return str(record_of(info, "merge").get("strategy") or "").strip().lower()


# What each of these leaves in the base is checkable without a recorded subject: the tip itself, or
# its patches. A squash, or a strategy no list knows, may leave nothing to look for.
SELF_EVIDENT = ("merge-commit", "fast-forward", "rebase")


class PrRefusal(str):
    """Why a merged PR does not prove this work; `step` is its way out. `--force` reaches it."""
    step = ""

    def __new__(cls, reason: str, step: str):
        self = super().__new__(cls, reason)
        self.step = step
        return self


class Unanswered(str):
    """The reason of a `merge` record that stands while the provider says nothing of its PR."""


def merge_exit(info: dict, remote: str = "origin", tasks: str = "", reason: str = "") -> str:
    """The ways out of a `merge` record the git contradicts: the record is write-once, so a merge
    the git cannot recognise closes only on a person's word. `tasks` is `tasks_exit`: with work
    still open, that comes first and `--force` is not offered. A `PrRefusal` names its own step."""
    base, remote = record_of(info, "branch").get("base") or "<base>", without_credentials(remote)
    if tasks:
        return (f"{tasks}: it archives once the merge is in {remote}/{base} "
                f"(`{shell_line(['git', 'fetch', remote, base])}` when that copy is stale) and "
                f"otherwise names the next step; given up: "
                f"`cq specs promote {info['id']} --to archive --outcome abandoned`")
    force = f"`cq specs promote {info['id']} --to archive --outcome done --force`"
    if isinstance(reason, PrRefusal):
        return f"{reason.step}; a person who confirmed nothing is missing closes it with {force}"
    return (f"not merged yet: merge it, then run `cq specs reconcile --write`; already merged: run "
            f"`{shell_line(['git', 'fetch', remote, base])}` and retry, and if it is still refused "
            f"a person who "
            f"confirmed the merge closes it with {force}")


def open_tasks(info: dict, backend, root: str) -> tuple[list[dict], int]:
    """`open_rows` of one spec, its members read and derived here."""
    ids = [i["spec"] for i in parse_items(info) if i["spec"]]
    derived = None
    if ids:
        members, unreadable = read_members(backend, ids, root)
        derived = derive(backend, info, members, unreadable, root, pr_states(members, root))
    return open_rows(info, derived)


def tasks_exit(info: dict, backend, root: str) -> str:
    """How many tasks of a spec `reconcile` refused are open and how each closes, or "". It never
    offers `--force`: that would archive as done what nobody finished. A member of a composite is
    named, never offered a tick: its state is derived, and `cq specs task` refuses it."""
    still, total = open_tasks(info, backend, root)
    if not still:
        return ""
    task = f"cq specs task {info['id']}"
    members = [t for t in still if t.get("spec")]
    steps = []
    if len(members) < len(still):
        steps.append(f"check each finished one (`{task} --check <task>`) or descope it "
                     f"(`{task} --descope <task> --reason <why>`)")
    if members:
        named = ", ".join(f"{t['text']} (spec {t['spec']}, {t['state']})" for t in members)
        steps.append(f"close the open member(s) {named} by archiving each as done or abandoned")
    return (f"{len(still)} of {total} tasks still open: {' and '.join(steps)}, then run "
            f"`cq specs reconcile --write`")


def _carries(git, work_tip: str, base_ref: str) -> bool:
    """Whether `base_ref` holds the whole work: the tip, or a patch-equivalent of every commit. A
    git that fails denies nothing."""
    ancestor = git("merge-base", "--is-ancestor", work_tip, base_ref)
    if ancestor is None or ancestor.returncode != 1:
        return True
    cherry = git("cherry", base_ref, work_tip)
    if cherry is None or cherry.returncode != 0:
        return True
    marks = cherry.stdout.splitlines()
    return bool(marks) and all(mark.startswith("-") for mark in marks)


def _own_commits(git, head: str, work_tip: str, base_ref: str | None) -> int | None:
    """How many commits of the work are neither in the PR's `head` nor, by content, in the base;
    None when `head` is unknown or not in this clone."""
    if not re.fullmatch(r"[0-9a-fA-F]{7,64}", head):
        return None
    known = git("cat-file", "-e", f"{head}^{{commit}}")
    if known is None or known.returncode != 0:
        return None
    span = (["--cherry-pick", "--right-only", f"{base_ref}...{work_tip}"] if base_ref
            else [work_tip])
    counted = git("rev-list", "--count", *span, "--not", head)
    return int(counted.stdout) if counted is not None and counted.returncode == 0 else None


def _landed(git, info: dict, work_tip: str, base_ref: str) -> bool:
    """Whether `base_ref` shows the recorded merge of a work it does not carry whole: the commit of
    an older `{strategy, commit}` record, or a commit with the recorded subject (a provider's
    ` (#n)` aside). It says nothing of a commit added to the work after that merge.

    A subject recorded as `X (9)` matches the provider's `X (#9)` only when 9 is the recorded PR:
    another number is another work (spec 2542)."""
    merge = record_of(info, "merge")
    commit = str(merge.get("commit") or "").strip()
    if re.fullmatch(r"[0-9a-fA-F]{7,64}", commit):
        found = git("merge-base", "--is-ancestor", commit, base_ref)
        if found is not None and found.returncode == 0:
            return True
    subject = _recorded_subject(merge)
    if subject:
        number = epic.pr_number(info) or merge_pr(info)
        numbered = (f"{subject.removesuffix(f'({number})')}(#{number})"
                    if number and subject.endswith(f" ({number})") else subject)
        log = git("log", "--format=%s", f"{work_tip}..{base_ref}")
        if log is not None and log.returncode == 0 and any(
                line == numbered or subject in (line, re.sub(r" \(#\d+\)$", "", line))
                for line in log.stdout.splitlines()):
            return True
    return False


def merge_pr(info: dict) -> str | None:
    """The PR number only the `merge` record carries (`merge.pr`, a number or a URL); None when the
    `pr` record already names one."""
    if epic.pr_number(info):
        return None
    found = re.search(r"(\d+)$", str(record_of(info, "merge").get("pr") or "").strip())
    return found.group(1) if found else None


def _recorded_subject(merge: dict) -> str:
    """The subject that names a merge commit, empty when absent or an explicit none."""
    subject = str(merge.get("subject") or "").strip()
    return "" if RECORD_NONE_RE.match(subject) else subject


def merge_evidence(info: dict, root: str, remote: str = "origin", *, fetch: bool = True,
                   ask_pr: bool = True) -> tuple[bool, str]:
    """The store is the quenching ref: an archive is visible at once while its PR can still stall.
    `fetch=False` and `ask_pr=False` keep the answer offline, for a caller that already fetched.

    A `merge` record answers unless the git contradicts it (spec 2535): it may have been stamped by
    a run that stopped before the merge. Where the git cannot tell, the record stands."""
    unreadable = unreadable_evidence(info)
    if unreadable:
        return False, unreadable
    if not isolated(info):
        return True, "no isolated work ref"
    rec = info["frontmatter"]["branch"]
    work = str(rec["work"]).strip()
    base = str(rec.get("base") or "").strip()
    merge, strategy = record_of(info, "merge"), merge_strategy(info)

    def git(*args):
        try:
            return subprocess.run(["git", *args], cwd=root, capture_output=True,
                                  text=True, encoding="utf-8", errors="replace", timeout=30)
        except (OSError, subprocess.SubprocessError):
            return None

    if fetch:
        git("fetch", "--quiet", remote, base)
    work_tip = work_ref = None
    for ref in (f"refs/heads/{work}", f"refs/remotes/{remote}/{work}"):
        resolved = git("rev-parse", "--verify", f"{ref}^{{commit}}")
        if resolved is not None and resolved.returncode == 0:
            work_tip, work_ref = resolved.stdout.strip(), ref
            break
    if strategy and not work_tip:
        return True, "merge record"
    unmoved = False
    if work_ref == f"refs/heads/{work}":
        # A branch just cut, or one that only fast-forwarded, is an ancestor of the base like a
        # merged one; only a reflog entry that committed on it tells them apart — the slot
        # reclaim's own rule. A remote-only ref was pushed, so it is judged by ancestry alone.
        from quenching.git.slots import has_own_work
        unmoved = not has_own_work(root, work)
    base_refs = []
    for ref in (f"refs/remotes/{remote}/{base}", f"refs/heads/{base}"):
        resolved = git("rev-parse", "--verify", f"{ref}^{{commit}}")
        if resolved is not None and resolved.returncode == 0:
            base_refs.append(ref)
    landed = False
    if strategy:
        # The local base counts here: a local merge is recorded before its push.
        if not base_refs or any(_carries(git, work_tip, ref) for ref in base_refs):
            return True, "merge record"
        landed = any(_landed(git, info, work_tip, ref) for ref in base_refs)
    base_ref = base_refs[0] if base_refs else None
    if work_tip and base_ref and not unmoved and not strategy:
        ancestor = git("merge-base", "--is-ancestor", work_tip, base_ref)
        if ancestor is not None and ancestor.returncode == 0:
            return True, f"work ref is in {base_ref}"
    number = pr = None
    if ask_pr:
        only_merge = merge_pr(info)
        number = only_merge or epic.pr_number(info)
        asked = ({**info, "frontmatter": {**info["frontmatter"], "pr": {"number": only_merge}}}
                 if only_merge else info)
        pr = epic._pr_view(asked, epic._provider(root), root, 15) if number else None
        if pr:
            refusal = _pr_refusal(info, git, (number, *pr), work_tip, base_ref,
                                  only_merge=bool(only_merge), landed=landed)
            if refusal:
                return False, refusal
            if pr[0] == "MERGED":
                return True, f"PR #{number} merged"
    stands = Unanswered("merge record") if number and not pr else "merge record"
    if landed:
        return True, stands
    if strategy:
        if (strategy not in SELF_EVIDENT and not pr
                and not (_recorded_subject(merge) or merge.get("commit"))):
            return True, stands
        return False, (f"the `merge` record says `{strategy}`, but {work} has commits that are not "
                       f"in {without_credentials(remote)}/{base} and nothing there shows that merge")
    if unmoved:
        return False, f"{work} has no commits of its own and no merged PR is recorded"
    return False, f"{work} is not in {without_credentials(remote)}/{base} and no merged PR is recorded"


def _pr_refusal(info: dict, git, pr: tuple, work_tip: str | None, base_ref: str | None,
                *, only_merge: bool, landed: bool) -> str:
    """Why the recorded PR leaves the work unproven, or "" (epic 2541, D1). `pr` is
    `(number, state, head branch[, head commit])`; `landed` is the recorded subject in the base."""
    number, state, head = pr[:3]
    oid = pr[3] if len(pr) > 3 else ""
    branch = info["frontmatter"]["branch"]
    work, base = str(branch["work"]).strip(), str(branch.get("base") or "").strip() or "<base>"
    if state != "MERGED":
        # The squash of an earlier PR may be in the base while this one still carries the rest.
        if not landed or state != "OPEN":
            return ""
        return (f"PR #{number} of {work} is still open" if head in ("", None, work) else
                f"PR #{number}, recorded for {work}, is still open and comes from {head}")
    if head and head != work:
        return PrRefusal(
            f"PR #{number} merged {head}, not {work}",
            f"record this work's own PR (`cq specs record {info['id']} pr --set number=<n>`) and "
            f"run `cq specs reconcile --write`")
    if not work_tip:
        return ""
    own = _own_commits(git, oid, work_tip, base_ref)
    if own:
        return PrRefusal(
            f"PR #{number} merged {work} at {oid[:9]}, and the branch has {own} commit(s) of its "
            f"own after that",
            f"deliver them in a new PR (`{shell_line(['cq', 'git', 'push', '--branch', work])}`, then "
            f"`{shell_line(['cq', 'git', 'pr', 'create', '--base', base, '--head', work])} "
            f"--title <title> --spec {info['id']}`) and run "
            f"`cq specs reconcile --write` after its merge")
    if own is None and only_merge and not landed:
        return PrRefusal(
            f"PR #{number} of the `merge` record merged, but "
            + (f"its head {oid[:9]} is not in this clone" if oid else "its head is not reported")
            + f", so what {work} holds beyond it is unknown",
            ("run `cq specs reconcile --write`, which fetches every branch; still unknown: " if oid
             else "") + f"compare {work} with what the PR merged")
    return ""


def closed(info: dict | None, root: str) -> bool:
    """`records.terminal` for a reader of leases: a `merge` record the git contradicts closes
    nothing, so the build that holds the spec keeps it (spec 2542). Local refs only."""
    if not terminal(info):
        return False
    return (info["phase"] == "archive" or bool(info["frontmatter"].get("outcome"))
            or merge_evidence(info, root, fetch=False, ask_pr=False)[0])


def _merge_beside_tasks(info: dict, root: str, remote: str | None) -> tuple[str, str]:
    """`(what the merge lacks, what `--force` then does)` for the refusal over open tasks, both ""
    when the merge is proven. With nothing recorded the git is not asked: `--force` stops there."""
    if not isolated(info):
        return "", ""
    if not (merge_strategy(info) or merge_pr(info) or epic.pr_number(info)):
        return "", " (it waives the open tasks, never a missing merge)"
    merged, reason = merge_evidence(info, root, remote or "origin")
    if merged:
        return "", ""
    if unreadable_evidence(info) or not (merge_strategy(info) or isinstance(reason, PrRefusal)):
        return reason, " (it waives the open tasks, never the merge)"
    return reason, " only once a person confirmed both"


# What the last delivery leaves as its proof. `branch` is one: after a merge commit its tip is in the
# base for good.
DELIVERY_RECORDS = ("outcome", "branch", "pr", "merge")


def _retire_delivery(info: dict, root: str, remote: str) -> tuple[str, list[str], str]:
    """`(text, names, unproven)` of a spec leaving the archive: the records of its last delivery go
    from the frontmatter to one `## Discoveries` line, so they never prove the redone work (spec
    2543).

    Without a proven merge (`unproven` says why), whatever the `outcome`, only `outcome` goes: the
    other records name the work to resume and keep its merge gate. A silent provider proves nothing."""
    fm = info["frontmatter"]
    names = [n for n in DELIVERY_RECORDS if fm.get(n)]
    merged, reason = merge_evidence(info, root, remote)
    unproven = "" if merged else reason
    if isinstance(reason, Unanswered):
        unproven = f"the provider did not answer about PR #{merge_pr(info) or epic.pr_number(info)}"
    if unproven:
        names = [n for n in names if n == "outcome"]
    if not names:
        return info["text"], [], unproven
    shown, text = [], info["text"]
    for name in names:
        value = fm[name]
        if isinstance(value, dict):
            value = "{" + ", ".join(f"{k}: {v}" for k, v in value.items()) + "}"
        shown.append(f"{name}: " + " ".join(str(value).split()))
        text = drop_frontmatter_record(text, name)
    edited = derive_info(info, text)
    section = edited["sections"].get("Discoveries")
    prior = f"{section['body'].rstrip()}\n" if section and section["filled"] else "\n"
    text, _ = upsert_section(edited, "Discoveries", f"## Discoveries\n{prior}- reopened from the "
                             f"archive; records of the previous delivery: {'; '.join(shown)}\n")
    return text, names, unproven


def _unmerged_step(info: dict, remote: str, reason: str, tasks: str = "") -> str:
    """The way out of an unproven merge. Where no record claims one, `--force` is not offered."""
    if tasks or merge_strategy(info) or isinstance(reason, PrRefusal):
        return merge_exit(info, remote, tasks, reason)
    return ("write ## Outcome, open the PR, and archive after the merge "
            "(cq specs reconcile)")


def _reopened_exit(info: dict, backend, root: str, remote: str, unproven: str) -> str:
    """The ways on from a reopened spec. "Nothing to redo" is offered only over a proven merge, as the
    next step: `promote` itself names what its other gates still miss."""
    sid, base = info["id"], record_of(info, "branch").get("base") or "<base>"
    work = str(record_of(info, "branch").get("work") or "").strip()
    if unproven and not work:
        return (f"the merge is not proven ({unproven}), so its records stay; before resuming, add the "
                f"missing `work` to that record in the spec's document")
    if unproven:
        step = _unmerged_step(info, remote, unproven, tasks_exit(info, backend, root))
        return (f"the merge of {work} is not proven ({unproven}), so its "
                f"records stay and the work resumes on that branch; {step}")
    closing = f"`cq specs promote {sid} --to archive --outcome done`"
    if open_tasks(info, backend, root)[0]:
        closing = (f"check or descope each open task (`cq specs task {sid} --check <task>`, or "
                   f"`--descope <task> --reason <why>`), then {closing}")
    return (f"to redo the work, cut and record a new branch before the first commit: `cq git "
            f"worktree acquire --branch plan/{sid}-<new-name> {shell_line(['--base', base])} --spec {sid}` (with no "
            f"`branch` record, `promote` does not check the merge); with nothing to redo, the next step "
            f"is: {closing}, which names whatever is still missing (open tasks, the sweep)")


def _complete_outcome(args, backend, info: dict, root: str, out: Emitter) -> int:
    """The `outcome` an archived spec is missing, and nothing else: no move, no other record, no
    entry gate. `done` needs a recorded or checkable delivery, which `--force` does not waive."""
    sid, outcome = info["id"], args.outcome
    held = str(info["frontmatter"].get("outcome") or "").strip()
    if held:
        code = "sp-same-phase" if args.to else "sp-terminal-phase"
        message = f"'{sid}' is already in archive/ with outcome '{held}', which is never replaced"
        out.emit(args.json, {"ok": False, "code": code, "id": sid, "phase": "archive",
                             "outcome": held, "message": message}, f"refused: {message}")
        return 2
    if outcome == "done":
        merged, reason = merge_evidence(info, root, getattr(args, "remote", None) or "origin")
        # With no isolated work ref the evidence has nothing to check: only the record proves it.
        if merged and not isolated(info) and not merge_strategy(info):
            merged, reason = False, "it has no `merge` record and no work ref to check"
        if not merged:
            message = (f"cannot record `done` on archived '{sid}' without a proven merge — "
                       f"{reason}; record the delivery (`cq specs record {sid} merge --set "
                       f"strategy=<strategy> --set subject=<merge subject>`) and retry, or "
                       f"`cq specs promote {sid} --outcome abandoned`")
            out.emit(args.json, {"ok": False, "code": "sp-not-merged", "id": sid,
                                 "reason": reason, "message": message}, f"refused: {message}")
            return 2
    if args.dry_run:
        out.emit(args.json, {"ok": True, "dryRun": True, "id": sid, "from": info["folder"],
                             "to": "archive", "outcome": outcome, "warn": []},
                 f"dry-run: would record outcome: {outcome} on {sid}")
        return 0
    backend.write_spec(info, set_frontmatter_key(info["text"], "outcome", outcome))
    from quenching.specs.commands.push import card_failures, card_warnings  # deferred: writes only
    failures = card_failures(backend)
    out.emit(args.json, {"ok": True, "id": sid, "from": info["folder"], "to": "archive",
                         "outcome": outcome, "warn": [],
                         **({"cardFailures": failures} if failures else {})},
             f"recorded on {sid}: outcome: {outcome}" + card_warnings(failures))
    return 0


def cmd_promote(args, root: str, out: Emitter, backend=None) -> int:
    """The one remaining transition: `plans/` -> `archive/`, closing a spec out.

    v3 has a single hop. The `backlog/` -> `ready/` promote is gone with the folders — it
    recorded that a human said go, and that is now `approved:` in frontmatter — with `by:`
    naming whose authority it carries — which no file move is needed to express. What is left refuses (exit 2) with the missing list
    rather than warning, because a gate that warns is not a gate.

    On a spec already in the archive, `--outcome` records the one it is missing
    (`_complete_outcome`).

    The file is MOVED, never renamed: the date prefix was stamped at capture and the
    basename is the spec's identity for its whole lifecycle. Git detects the rename by
    content, so `git log --follow` reads as one history without this tool shelling out.

    `backend` and `args.fetch` are for a caller that already holds the store and already
    fetched: `reconcile`'s dry run, which asks these gates what `--write` would answer."""
    if backend is None:
        backend, err = open_backend(root)
        if err:
            return out.emit_err(args.json, err)
    info, err = read_one(backend, args.spec, out)
    if err:
        return out.emit_err(args.json, err)
    if info["phase"] == "archive" and args.outcome and args.to in (None, "archive"):
        return _complete_outcome(args, backend, info, root, out)
    dest = args.to or _next_phase(info["phase"])
    if not dest:
        out.emit(args.json,
                 {"ok": False, "code": "sp-terminal-phase", "id": info["id"],
                  "phase": info["phase"],
                  "message": f"'{info['id']}' is already in {info['phase']}/ — "
                             f"nowhere to promote"},
                 f"refused: '{info['id']}' is already in {info['phase']}/")
        return 2
    if dest not in PHASES:
        out.emit(args.json, {"ok": False, "code": "sp-unknown-phase", "phase": dest,
                             "message": f"'{dest}' is not a phase folder"},
                 f"error: '{dest}' is not a phase folder")
        return 2
    if dest == info["phase"]:
        out.emit(args.json,
                 {"ok": False, "code": "sp-same-phase", "id": info["id"], "phase": dest,
                  "message": f"'{info['id']}' is already in phase {dest}"},
                 f"refused: '{info['id']}' is already in phase {dest}")
        return 2

    gates = gate_report(info, dest)
    # A present-but-empty section is malformed in ANY phase (`validate` reports it as an error
    # everywhere), so the entry gate's own list is not the whole of it: an archived spec must not
    # carry a heading that is neither an answer nor a not-yet, whichever section it is.
    for h in canonical_headings():
        if section_state(info["sections"], h) == "empty" and h not in gates["malformed"]:
            gates["malformed"].append(h)
            gates["ok"] = False
    # A heading written twice is read as its FIRST copy only, so the gate cannot vouch for the
    # second; `--force` does not reach it either (it only waives open tasks, below).
    dups = duplicate_headings(body_after_frontmatter(info["text"]))
    if dups:
        out.emit(args.json,
                 {"ok": False, "code": "sp-duplicate-heading", "id": info["id"],
                  "duplicates": dups,
                  "message": f"cannot promote '{info['id']}' to {dest}/ — "
                             f"{', '.join('## ' + h for h in dups)} appears more than once; "
                             "rewrite each with `cq specs section` (the rewrite drops the copies)"},
                 f"refused: cannot promote '{info['id']}' to {dest}/ — duplicate heading "
                 f"{', '.join('## ' + h for h in dups)}")
        return 2
    if not gates["ok"]:
        obj = {"ok": False, "code": "sp-gate-unmet", "id": info["id"],
               "from": info["phase"], "to": dest,
               "missing": gates["missing"], "malformed": gates["malformed"],
               "message": f"cannot promote '{info['id']}' to {dest}/ — "
                          f"{len(gates['missing'])} missing, {len(gates['malformed'])} empty"}
        human = [f"refused: cannot promote '{info['id']}' to {dest}/"]
        if gates["missing"]:
            human += [f"  missing:   ## {h}" for h in gates["missing"]]
        if gates["malformed"]:
            human += [f"  empty:     ## {h}  (write `- none — <reason>` or fill it)"
                      for h in gates["malformed"]]
        out.emit(args.json, obj, "\n".join(human))
        return 2

    outcome, text, retired, unproven = None, info["text"], [], ""
    remote = getattr(args, "remote", None) or "origin"
    if dest == "plans":
        unreadable = unreadable_reason(info, "branch", "pr", "merge")
        if unreadable:
            message = f"cannot reopen '{info['id']}' — {unreadable}"
            out.emit(args.json, {"ok": False, "code": "sp-record-unreadable", "id": info["id"],
                                 "reason": unreadable, "message": message},
                     f"refused: {message}")
            return 2
        text, retired, unproven = _retire_delivery(info, root, remote)
    if dest == "archive":
        outcome = args.outcome or "done"
        if outcome not in OUTCOMES:
            out.emit(args.json, {"ok": False, "code": "sp-bad-outcome", "outcome": outcome,
                                 "message": f"--outcome must be one of {', '.join(OUTCOMES)}"},
                     f"error: --outcome must be one of {', '.join(OUTCOMES)}")
            return 2
        # A task no reader counts cannot be waived as an open one: `--force` does not reach it.
        malformed = (malformed_tasks_error(info, f"cannot archive '{info['id']}' as done")
                     if outcome == "done" else None)
        if malformed:
            return out.emit_err(args.json, malformed)
        # Only the answer closes an open block, so `--force` does not reach it either.
        if outcome == "done" and (why := open_block(info)) is not None:
            message = (f"cannot archive '{info['id']}' as done with an open block — {why}; once "
                       f"answered: `{unblock_command(info['id'])}` (`--force` does not waive it), "
                       "or --outcome abandoned")
            out.emit(args.json, {"ok": False, "code": "sp-open-block", "id": info["id"],
                                 "reason": why, "message": message}, f"refused: {message}")
            return 2
        # An abandoned spec is EXPECTED to have open tasks — refusing there would make
        # every abandonment a forced promote. Only `done` has to be true.
        # `task --descope` deliberately closes its box as `[x] … — descoped: …` and writes
        # the reason into `## Outcome`; it is therefore a truthful closed task here, unlike
        # `[!]`, which remains open and still refuses a `done` archive.
        still, total_items = open_tasks(info, backend, root)
        if outcome == "done" and still and not args.force:
            unproven, waives = _merge_beside_tasks(info, root, remote)
            out.emit(args.json,
                     {"ok": False, "code": "sp-open-tasks", "id": info["id"],
                      "open": len(still), "total": total_items,
                      "openTasks": [{"id": t["id"], "text": t["text"], "state": t["state"]}
                                    for t in still],
                      **({"unmerged": unproven} if unproven else {}),
                      "message": f"{len(still)} of {total_items} tasks still open"
                             + (f", and {unproven}" if unproven else "")
                             + f" — pass --force{waives}, or --outcome abandoned"},
                     f"refused: {len(still)} of {total_items} tasks still open in "
                     f"'{info['id']}'\n" +
                     "\n".join(f"  [{t['state']}] {t['text'][:70]}" for t in still[:8]) +
                     (f"\n  and {unproven}" if unproven else "") +
                     f"\n  pass --force to archive anyway{waives}, or --outcome abandoned")
            return 2

        if outcome == "done" and is_declared_epic(info) and not any(
                i["spec"] for i in parse_items(info)):
            message = (f"cannot archive declared epic '{info['id']}' as done with no member — add "
                       f"one with `cq specs link add`")
            out.emit(args.json, {"ok": False, "code": "sp-epic-empty", "id": info["id"],
                                 "message": message}, f"refused: {message}")
            return 2

        unreadable = (unreadable_evidence(info) or unreadable_reason(info, "approved", "swept")
                      if outcome == "done" else None)
        if unreadable:
            message = f"cannot archive '{info['id']}' as done — {unreadable}"
            out.emit(args.json, {"ok": False, "code": "sp-record-unreadable", "id": info["id"],
                                 "reason": unreadable, "message": message},
                     f"refused: {message}")
            return 2

        if outcome == "done" and sweep_owed(info["frontmatter"]):
            message = (f"cannot archive '{info['id']}' as done — an autonomous conclude records "
                       "its step 6 sweep in `swept` (captured ids or none, declined count); "
                       "run the sweep and stamp it with specs_write(verb=\"record\", "
                       f"spec={info['id']}, name=\"swept\", fields={{captured, declined, date}}{root_arg()}), "
                       "`captured=none` when it found nothing")
            out.emit(args.json, {"ok": False, "code": "sp-unswept", "id": info["id"],
                                 "message": message},
                     f"refused: {message}")
            return 2

        if outcome == "done":
            merged, reason = merge_evidence(info, root, remote,
                                            fetch=getattr(args, "fetch", True))
            recorded = bool(merge_strategy(info)) or isinstance(reason, PrRefusal)
            if not merged and not (recorded and args.force):
                branch = info["frontmatter"]["branch"]
                step = _unmerged_step(info, remote, reason)
                message = (f"cannot archive '{info['id']}' as done before its work is merged — "
                           f"{reason}; {step}")
                out.emit(args.json,
                         {"ok": False, "code": "sp-not-merged", "id": info["id"],
                          "work": branch.get("work"), "base": branch.get("base"),
                          "reason": reason, "message": message},
                         f"refused: {message}")
                return 2

    if args.dry_run:
        out.emit(args.json,
                 {"ok": True, "dryRun": True, "id": info["id"], "from": info["folder"],
                  "to": dest, "outcome": outcome, "warn": gates["warn"],
                  **({"retired": retired} if retired else {})},
                 f"dry-run: would promote {info['id']}: {info['folder']} → {dest}" +
                 (f"  (outcome: {outcome})" if outcome else "") +
                 (f"  (to ## Discoveries: {', '.join(retired)})" if retired else ""))
        return 0
    # NO OCCUPIED-DESTINATION CHECK HERE ANY MORE. This verb used to join the DECLARED root
    # with `dest` and call `os.path.exists` on it — a question only a filesystem can answer,
    # asked by shared code that does not know whether one is involved. Under `github` or
    # `azure-boards` the path never exists and the check always passed; under `files` with the
    # specs worktree in use it measured a directory the backend does not write to. "Destination
    # taken" belongs to the backend to answer, and it raises `BackendRefusal` —
    # carried to exit 2 by `main`'s single conversion, like every other backend refusal, since
    # no command body ever branched on the old `sp-dest-exists` exit 1.
    #
    # The outcome is stamped BEFORE the hop, so the document that moves already carries it —
    # a backend whose move is not atomic must never be able to land an archived spec with no
    # outcome on it.
    step = (_reopened_exit(info, backend, root, remote, unproven)
            if unproven or set(retired) - {"outcome"} else "")  # before any write: it may fail
    if outcome:
        backend.write_spec(info, set_frontmatter_key(info["text"], "outcome", outcome))
    elif retired:
        backend.write_spec(info, text)
    try:
        backend.move_spec(info, dest)
    except BackendRefusal as refusal:
        if outcome:
            # The first step is already on the spec; saying so keeps the retry honest.
            refusal.err["outcomeWritten"] = True
            refusal.err["message"] = (f"{refusal.err.get('message', 'the move failed')} — the "
                                      f"outcome '{outcome}' was ALREADY written to "
                                      f"'{info['id']}' and the spec did not move; re-run promote")
        raise
    from quenching.specs.commands.push import card_failures, card_warnings  # deferred: writes only
    failures = card_failures(backend)
    out.emit(args.json,
             {"ok": True, "id": info["id"], "from": info["folder"], "to": dest,
              "outcome": outcome, "warn": gates["warn"],
              **({"retired": retired} if retired else {}), **({"next": step} if step else {}),
              **({"cardFailures": failures} if failures else {})},
             f"promoted {info['id']}: {info['folder']} → {dest}" +
             (f"  (outcome: {outcome})" if outcome else "") +
             (f"\n  moved to ## Discoveries: {', '.join(retired)}" if retired else "") +
             (f"\n  {step}" if step else "") +
             ("".join(f"\n  warning: ## {h} is empty" for h in gates["warn"])) +
             card_warnings(failures))
    return 0
