---
allowed-tools: Bash(cq:*), Bash(cq.cmd:*), Bash(git worktree:*), Bash(git merge:*), Bash(git rebase:*), Bash(git branch:*), Bash(python3:*), Read, AskUserQuestion
---

# /quenching-git merge — bring a branch home, on the human's own strategy

**Input**: `$ARGUMENTS` — a spec id (its `branch.work`/`branch.base` records name the branch and
target) or a bare branch name to merge into the resolved base. Omitted → ask.

The four strategies, the squash caveat and the post-merge worktree removal are in
[git/merge.md](.agents/quenching/references/git/merge.md).

## Workflow

### 1. Load the rules and resolve branch, base and checkout
```text
components_read(verb="read", path=".agents/quenching/references/git/merge.md", sections=["§Merge strategies", "§The squash caveat", "§The worktree is removed after a successful merge"])
components_read(verb="read", path=".agents/quenching/references/git/conventions.md", sections=["§The declared-directive layer"])
git_read(verb="conventions")   # `config.mergeSubject`, or absent
git_read(verb="base")
```

```bash
git worktree list --porcelain
```
An ID in `$ARGUMENTS` → `specs_read(verb="status", spec=<id>)`, its `branch.work` is the branch
to merge and `branch.base` the target (falling back to `git_read(verb="base")`'s answer where absent). A bare
branch name → merge it into `git_read(verb="base")`'s answer. No checkout in the worktree list holds the base
→ **stop without merging**, naming the base and the fix (provide a checkout or add a worktree of it
outside this command).
Base = the integration branch (`flow: integration`) → `git_read(verb="window_check", base=<base>, head=<branch>,
source=<branch>)`, the same answer `git_external(verb="pr_merge")` gives. Exit 1 → stop: `release-window` is a
**wait**, named with `window.spec` and `window.openedAt`; `release-window-unreadable` is reported with its message.
**Done when:** the branch, the base, and the checkout that holds it are all resolved and no window holds
the branch, or the run has stopped on one of them.

### 2. Offer the strategy, and the branch's fate under squash
Show the trade in one line each, from §Merge strategies, and put it on ONE decision sheet ([specs-develop/questions.md](.agents/quenching/references/specs-develop/questions.md) §1) that ends the turn; the options
of `D1`, with A the recommended one:

- **A (recommended) merge commit** — every per-task commit stays on the base, one extra commit.
- **B squash** — one commit on the base; the per-task commits survive only on the branch itself.
- **C rebase** — linear history, per-task commits preserved through the rewrite.
- **D fast-forward** — nothing rewritten or added; only possible when the base has not moved.

**Squash chosen → offer, separately, not to delete the branch**: deleting it strands every commit
subject the archived record resolves against. The offer records the human's preference; this command
deletes no branch. **Done when:** the strategy is chosen, and, under squash, the
branch-survival preference is recorded.

### 3. Run it in the base's own checkout
The subject the strategy writes follows §The declared-directive layer's table:
`config.mergeSubject` from step 1 where declared, else the target's docs, else
`plan/<id>-<handle>: merge (<strategy>)` from [git/commit.md](.agents/quenching/references/git/commit.md)
§Commit messages. `fast-forward` writes no commit, so it has no subject to govern.
```bash
git -C <the checkout from step 1> <the chosen strategy's command>
```
Rebase is the exception: run the commands of §Rebase runs where the branch is, from step 1's load.
`git checkout <base>` fails from inside a worktree (`fatal: '<base>' is already used by worktree at …`, exit 128), hence `git -C`. A failure is reported verbatim; nothing downstream runs. A merge **stopped on a conflict** names
`/quenching-git conflict-resolve` as the flow that resolves it.

Then prove it, except under squash: `git branch --merged <base> --list <branch>` prints the branch.
Empty output means the work is not in the base: report it and record nothing. **Done when:** the
merge exited 0 and the proof printed the branch (squash: exit 0 alone), or the run has stopped on
its failure.

### 4. Stamp, with an ID
```text
specs_write(verb="record", spec=<id>, name="merge", fields={"strategy": "<strategy>", "subject": "<the merge commit's subject, or 'none — <why>' under fast-forward/rebase>"})
```
Only after step 3 is done. No ID → nothing to stamp.
A local merge is not a sync point of the git spec store, so the stamp stays in the clone's pending
commit; send it, with every other pending write, in the same call:
```text
specs_external(verb="push")
```
Then close the spec, now that its work is merged — the archive waits for the merge, and this is
the merge:
```text
specs_write(verb="reconcile", write=true)
```
A `needs-human` row (an open block, `## Outcome` not written, a task still open, a `merge` record the git
contradicts, a merged PR that lacks commits of the branch, among others) is reported with its `why` and never forced.
An open block closes only on the person's answer, never yours: `cq specs discover <id> 'unblocked: <answer>'`. <!-- cli: the person types it -->
Then bring the local base up to the remote with `git_write(verb="refresh")`: fast-forward only, it keeps uncommitted
changes and switches no branch, and a `diverged` or `merge-refused` result is reported, never forced.
**Done when:** the record is stamped and pushed and the spec archived or its `needs-human` row
reported (with an ID), or explicitly skipped (without one).

### 5. Remove the worktree, only after a verified merge
Only when a **separate** worktree holds the merged branch (in step 1's list, or the slot step 3
took) and step 3 is done. A **slot** (`../<repo>-slot-<n>`) is never removed here: step 4's
`reconcile` already released it (its row's `slot`), and a slot it could not release stays held
with the reason reported. A slot still locked to the merged branch with **no** `reconcile` row
(no ID, or a spec archived by an earlier write), or whose lock names the branch instead of a spec id
(a rebase took it, in this run or in the one a conflict stopped), is released here —
never `git_write(verb="worktree_retire")`, which removes worktrees and refuses a locked slot:
```text
git_write(verb="worktree_release", path=<the slot path>, branch=<the merged branch>)
```
`branch` is the proof of which slot is meant, so it is never dropped: without it, another live
session's slot is refused `git-worktree-release-held`, and a slot that moved to another branch is
refused either way.
Any other worktree:
```bash
git -C <the base's checkout> worktree remove <the worktree path>
```
`git worktree remove` without `--force` refuses a tree holding modified or untracked files; report the refusal and leave the worktree standing. Releasing a slot deletes the branch when the remote base (with no remote, the local one) already contains it:
report the release's `branchDeleted`. A release refused, or exiting 1, leaves the slot held: report
its message. **Done when:** the worktree is removed or its slot released, refused with its own error
reported, or the step was skipped because there was none to remove.

### 6. Report
State the strategy, the merge commit (or the explicit none) and **which layer governed its
subject**, what was stamped, and the worktree's fate. **Done when:** all four are named.

## Invariants

- Merge with `git -C` in a checkout that already holds the base; remove the worktree, without `--force`, only after step 3's merge is proven.
- Offer the strategy; the human chooses it.
- Read declared conventions; never install `docs/standards/git/**` into the target or write
  `gitConventions` into its `.agents/quenching.json`.
