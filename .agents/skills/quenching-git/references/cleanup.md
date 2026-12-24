---
allowed-tools: Bash(cq:*), Bash(cq.cmd:*), Bash(python3:*), Read, AskUserQuestion 
---

# /quenching-git cleanup — prune what `git_read(verb="stale")` already found

**Input**: `$ARGUMENTS` — optional `remote:<name>`; omitted → `origin`. This command always starts
from a fresh report for the selected remote.

## Workflow

### 1. Ask the tool for the current report
```text
git_read(verb="stale", remote=<remote>, full=true)
```
`full=true` is required: without it the report omits `worktrees`, `heldSlots`, `manifest` and `groups`, and carries only their `counts`.
The `full` emission fits the MCP guard (50 000 compact characters): `dateSource` is stated once at the top level, and when the whole
does not fit the informative fields go first — `omitted` lists them (`action.argv`, `heldSlots`, `worktrees`, `groups`; an omitted
`groups` means grouping the candidates yourself from the manifest rows), then the preserved `branch` rows from the end of the
`manifest` (`preservedCut` counts them by kind and by block reason), then the rows of `staleBranches`, `remoteBranches` and `keptBranches`, in that order (`listsCut` counts them by list), and only then the candidate `branch` and `remote-branch` rows (`candidatesCut` counts them by kind). **`manifestComplete: false` means `manifestMissing` rows are not in hand**: say how many, offer for pruning only the rows
shown, never read the manifest as the complete list, and tell the human that pruning what is shown and running cleanup again shows the rest. Worktree and slot rows, `workarea` paths and blockers are never cut. **`overBudget: true` means nothing else may fall and the payload still passes the budget**: the cuts above were made and are declared, so it is not whole. The payload then opens with the counts and the candidate rows, so a truncated answer (`truncated: true`, JSON cut in `text`) still shows them: prune from those rows. For the rest, or if the call fails, use the CLI instead of the MCP: `cq git stale --full --json`. <!-- cli: fallback -->
While a `branch` or `remote-branch` candidate exists, at least one such row is always shown (the shortest). A name cut from a list or from the `manifest` is in `cq git stale --json` on the CLI, which lists every branch uncut. <!-- cli: fallback -->
The report contains local `staleBranches` (removable), `keptBranches` (staying, with reasons), fetched `remoteBranches` from `<remote>`, registered
`orphanWorktrees`, assessed `worktrees`, the `manifest` and its `groups`, and unregistered `unregisteredWorktrees` siblings with their path, branch and
size. A branch is removable only when merged into both the base and the fetched `remoteBase`
(`<remote>/<base>`); otherwise it is kept with `local-base-behind` (merged on the server only: the
local base needs updating), `not-in-remote-base` or `remote-base-unresolved` (`remoteBaseState`).
Each assessed worktree and its `manifest` entry carries
`ignored: {regenerable, unrecognized}` (in the `full` emission, `regenerable` and `unrecognized` are each a count plus their top-level directories; the exact `unrecognized` paths are in `git -C <worktree> status --ignored`; an empty class is absent). An otherwise eligible worktree with only
regenerable ignored content is `candidate` and `recommended: true`; unrecognized ignored content
makes it `preserved`, with blocker `ignored-content-unrecognized` and the paths grouped. A
worktree slot (`../<repo>-slot-<n>`) carries its `slot` number: a held slot is `locked`, and the
lowest-numbered free slots up to `shared.worktreeSlots.min` are `preserved` with blocker
`slot-floor` — warm on purpose. Only a free slot above the floor is a `candidate`
(`slot-above-floor`). A **held** slot appears in the `manifest` as `kind: slot`, never as
`kind: worktree`, and in `heldSlots` with its evidence: it is a `candidate` with reason
`archived-holder` only when every fact is in favour — the spec its lock names is in `archive` (or it is not archived but its HEAD is
no commit of that spec, subject `<its branch>: …` or a semantic one with a task id, its lock is older than 60 minutes and the spec has no live claim and the claims could be read, and the reason is then `parked-holder`), its
HEAD is contained in `<remote>/<base>`, its porcelain is clean, no ignored content sits outside the
regenerable class (`.quenching/handoff/` excepted: the release carries it
to the main checkout), and no process has its cwd inside it. Anything missing or contrary keeps it
`preserved` with the blocker named (`holder-not-archived`, `holder-unknown`, `holder-not-a-spec`,
`holder-recent`, `holder-claimed`, `claims-unreadable`, `foreign-lock`, `base-unresolved`, `unmerged-head`, `dirty`, `ignored-content-unrecognized`,
`process-in-slot`, `process-lookup-unavailable`, `inspection-failed`).
Then read the build folders, which git does not know: `git_read(verb="builds")` lists, for each
folder `shared.buildDirs` declares, its immediate children with size, last change, `blockers` and
`notOwned` (what another user, root included, owns). It removes nothing. It contacts no
remote.
What the blockers do not see, and the human must know before confirming:
- only a process's working directory is checked, not the files it holds open;
- a commit reachable only through the reflog (before an amend, a rebase or a reset) is not kept:
  an ordinary clone holds such commits, so they would block nearly every folder;
- "pushed" is what the remote-tracking refs on this machine say; nothing is fetched;
- a tag on a pushed commit does not block: the commits are safe, the tag's name and message may be lost;
- a worktree moved by hand, and not locked, reads as deleted: the clone goes and `git` stops working
  where the worktree now is (`git worktree repair <path>` before listing);
- regenerable folders (`node_modules`, `.venv`, `.cache` and the like) go with any edit made in them;
- a change made between the last check and the removal is not seen.
Where processes or mounts cannot be read (no `/proc`, as on macOS), every entry is kept.
`manifest` empty and no build entry → say so and stop; there is nothing to prune. The `manifest` is the complete list only when `manifestComplete` is `true`, so a candidate that sits in no legacy list (a detached worktree) still keeps the run going. Do not fetch or run `git
remote prune` here: if the caller needs newer remote facts, it must fetch explicitly and start a
fresh cleanup run. The report's `remote` must equal the selected remote. **Done when:** the manifest and the selected remote are in hand.

### 2. Let the human pick what to prune
The report's `manifest` lists every entry (all of them when `manifestComplete` is `true`): each carries a stable `id`, `kind`, `ref`, the
observed `tip`, `tipDate` (the committer date of that tip, never creation or last use; `null` when
unknown) with the top-level `dateSource`, `status` (`candidate` or `preserved`), `reasons`, the exact
`action` and a `recommended` flag. Show every `preserved` entry (kept branches, ineligible
worktrees) with its reasons as information under "kept — not removable", and do not include it in the
prune choices. Show each `unregisteredWorktrees` finding with its path, branch and size as
information too.

For branches, present concise choices, not one line per entry: summarize the report's `groups` (homogeneous
candidates by scope, kind, reasons and date provenance) with their count and `oldest`–`newest` tip
date, and expand an entry only when it stands alone. A group resolves to the `ids` it displays —
never to a target discovered later — and every selected item has its exact action available on
request (`git branch -d <branch>`, `git worktree remove <path>`; `git_external(verb="prune")` runs them).

Put ONE decision sheet ([specs-develop/questions.md](.agents/quenching/references/specs-develop/questions.md) §1) that ends the turn, with one decision per class that has something to choose:
**D1**, the local selection of branches; **D2**, the remote selection; **D3**, the worktree
selection; **D4**, the archived slots to release; and **D5**, the build paths to
delete. Each lists numbered choices and accepts several in the reply (`D1 1,3`), or `none`:

- **D1 — local branches:** list the local branch groups and items. Option A (recommended) is the
  `recommended` subset when the report marks one, else `none`; never "all".
- **D2 — remote branches:** list the branch groups and items from the fresh `remoteBranches`
  list, or from the `remote-branch` candidates of the `manifest` when `listsCut` names that list, with the same recommendation rule. Show each branch's exact destructive action
  `git push <remote> --delete <branch>`, which `git_external(verb="prune", remote_branch=<branch>)`
  runs. A remote branch is never included in the local selection.
- **D3 — worktrees:** list eligible (`candidate`) worktrees separately from branches; Option A
  (recommended) is this eligible subset, else `none`. Show each worktree's exact path and both
  ignored classes, read from the entry's `ignored` in `manifest` (the only place the full report
  carries it): `ignored.regenerable`, what removal would discard, as a `count` and the top-level
  directories holding it, and `ignored.unrecognized`, the same grouping (read the exact paths with `git -C <worktree> status --ignored` before the human decides). Show preserved worktrees under "kept — not removable" with their exact
  paths, blockers and both classes; never offer them for pruning.
- **D4 — archived slots:** list the `kind: slot` candidates with slot number, path, the spec its
  lock names, the tip, and the handoff files the release will move to the main checkout's
  `.quenching/handoff/` (never overwritten: a taken name gets a suffix). Option A (recommended) is
  this candidate subset, else `none`. A release detaches the slot at the base, unlocks it and
  deletes its merged branch; it never removes the directory. Show `preserved` slots under "kept —
  not removable" with their blockers; never offer them.

- **D5 — build folders:** list, numbered and with its full path, size and last change, each entry
  with no `blockers`; show the others under "kept — not removable" with their blockers, and each
  refused folder with its reason. Option A (recommended) is `none`. Say that the deletion cannot be
  undone, and that what `notOwned` counts stays: this command never uses `sudo`.

A recommendation never authorizes anything. Ask again on an unclear reply. A live `worktrees`
candidate is eligibility only: it is merged, clean and unlocked, which is not evidence that nobody
uses it. Ask for the owner's explicit confirmation that each selected worktree is inactive,
separate from the D3 selection; selecting it in D3 is not that confirmation. Without it, drop that
worktree. The same holds for each D4 slot: the evidence found no process in it, which is still not
the owner's word. A D5 pick is confirmed by the paths themselves: repeat the full paths and delete only after
the human says yes to that list. **Done when:** the D1 to D5 selections are settled, every selected item
has one explicit action, and each selected live worktree or slot has its own inactivity
confirmation or is dropped.

### 3. Delete the chosen branches
```text
git_external(verb="prune", branch=<branch>, expect_tip=<tip>, id=<id>)
```
`<id>` and `<tip>` are the ones the manifest displayed. The verb re-reads the stale report and acts only on a branch it still lists at that tip (exit 2 otherwise, and a moved tip means a fresh run);
git refusing (`error: the branch '<branch>' is not fully merged`, exit 1) → report why and leave it standing;
this command never escalates to `-D`. **Done when:** every chosen branch is deleted, or its refusal
is reported.

### 4. Remove the chosen worktrees
```text
git_external(verb="prune", worktree=<path>, expect_tip=<tip>, id=<id>, confirm_inactive=true)
```
`confirm_inactive=true` is passed only for a worktree the owner confirmed inactive. Orphan worktrees (directory missing) take neither flag. Worktree removal is **never --force**. A refusal (modified or untracked files inside) is reported with git's own
message, and that worktree is left standing. **Done when:** every chosen worktree is
removed, or its refusal is reported.

### 4b. Release the chosen archived slots
```text
git_external(verb="prune", slot=<path>, expect_tip=<tip>, id=<id>, confirm_inactive=true)
```
The verb re-reads the report and releases only a slot it still lists as a `kind: slot` candidate
at that tip and id (exit 2 otherwise), through `git_write(verb="worktree_release")` itself. A slot
whose holder is a live session is listed preserved, `holder-live`, with its `spec` and `session`:
report both and offer no command for it. Report each
release with the handoff files it moved (`handoff: [{from, to}]`) and whether the branch was
deleted; a release that stays held (exit 1) is reported with its message and the slot is left
standing. **Done when:** every chosen slot is released, or its refusal is reported.

### 5. Delete the chosen remote branches
```text
git_external(verb="prune", remote_branch=<branch>, remote=<remote>, expect_tip=<tip>, id=<id>)
```
Run this only for a selected item from the fresh `remoteBranches` list, or a `remote-branch` candidate of the `manifest` when that list was cut, after the separate remote
confirmation. The command is an external write: report its exact remote/branch and its output. A
refusal leaves the server branch standing; never retry with another command or infer success from a
local remote-tracking ref. **Done when:** every selected remote branch was deleted, or its refusal
was reported.

### 5b. Delete the confirmed build paths
```bash
cq git builds --delete <path> --delete <path>   # cli: no MCP tool removes files outside the repository
```
Pass only the full paths the human confirmed, as the listing printed them. Each is inspected again
right before its removal; a `refused`, `kept` (not owned by you) or `failed` path is reported as it
came and never removed by another command. A path under `partial` was only partly removed: say
that other files in it may already be gone. **Done when:** every confirmed path is removed or its
refusal is reported, with `freedBytes`.

### 6. Report
State what was deleted or released, the space the build paths freed, what was refused (and why),
and what was left untouched because it was never chosen. Separate local branches, remote branches, worktrees and slots in the
report, naming every handoff file moved to the main checkout. **Done when:** the three outcome
classes are named.

## Invariants

- Never delete a build path the human did not confirm by its full path, never with `sudo`, and
  never with `rm`: `cq git builds --delete` is the only removal. <!-- cli: flag -->
- Never prune a branch or worktree `git_read(verb="stale")` did not report.
- Never offer `keptBranches` or `preserved` manifest entries for pruning: each is listed with the reason it stays.
- Never offer a worktree with unrecognized ignored content for pruning.
- Never release a slot the report does not list as a `kind: slot` candidate, and never discard a
  `.quenching/handoff/` file: the release moves it to the main checkout.
- Never remove a live worktree without the owner's explicit inactivity confirmation, the displayed `id` and the approved tip.
- Never offer `unregisteredWorktrees` for pruning: `git worktree remove` does not act on an
  unregistered directory, and this class carries no action.
- Never delete a remote branch that `git_read(verb="stale")` did not report in `remoteBranches`, or as a `remote-branch` candidate of the `manifest` when that list was cut.
- Use only the selected remote (`origin` when omitted); a branch reported by another remote is not
  a candidate for this run.
- Never pre-select "all" in the prune offer — every item is the human's own pick.
- Never fetch or run `git remote prune` implicitly; the report is the fresh fact this run acts on.
- Never `git branch -D`, `git push --force`, or `git worktree remove --force`; a refusal is
  reported and the target is left standing for that specific refusal.
