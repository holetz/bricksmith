---
allowed-tools: Bash(cq:*), Bash(cq.cmd:*), Bash(git status:*), Bash(git branch --show-current:*), Bash(git rev-parse:*), Bash(git rev-list:*), Bash(git merge-base:*), Bash(git log:*), Bash(git show:*), Bash(git diff:*), Bash(git revert:*), Bash(python3:*), Read, AskUserQuestion
---

# /quenching-git revert — compensate one commit without rewriting history

**Input**: `$ARGUMENTS` — `commit:<ref>` names a commit or tag; `spec:<id> task:<id>` resolves the
recorded task subject to exactly one commit; append `mainline:<n>` when the target is a merge commit.
`spec:<id>` with no task takes the whole spec out of the integration branch, by PR, under the
integration flow (§The whole spec).
No input, an ambiguous subject or a missing target refuses without touching the index or history.

The commit contract in `.agents/quenching/references/git/commit.md` owns task subjects
and their anchor semantics. A successful revert of a task's implementing commit also reopens that
task with a reason: the task anchor is no longer true, and the explanation belongs in the spec's
`## Discoveries` section.

## Workflow

### 1. Confirm a safe starting point

Read the current branch, HEAD, working-tree status and resolved base:

```text
git_read(verb="base")
```

```bash
git status --porcelain
git branch --show-current
git rev-parse --verify HEAD
```

Refuse a dirty tree, detached HEAD, missing repository, or a request to rewrite history. The
operation runs on the current branch. **Done when:** the branch,
HEAD, base and clean-index precondition are known, or the refusal is reported.

### 2. Resolve one target and its task anchor

For `commit:<ref>`, resolve exactly one commit with `git rev-parse --verify <ref>^{commit}`. For
`spec:<id> task:<id>`, read `specs_read(verb="status", spec=<id>)`, select that task's recorded
subject, and run `git log --grep=<subject> --fixed-strings` until exactly one commit matches. Zero
or multiple matches refuse.
**Done when:** one target SHA, its source selector and — when applicable — its task anchor are
known, or the refusal names the ambiguity.

### 3. Inspect reachability, parent shape and effect

Confirm the target is an ancestor of the current branch with `git merge-base --is-ancestor`; read
parents with `git rev-list --parents -n 1`; show author, date, subject, files and summary with
`git show`; and show the inverse effect with `git diff <target>^ <target>`. A target outside the
current branch, a missing parent or an unsupported shape refuses. A merge commit requires an
explicit `mainline:<n>` naming one valid parent.
**Done when:** the exact target, parent/mainline choice, reachability and inverse effect are shown.

### 4. Show the revert and ask once

Show the branch, target SHA, original subject, author/date, files, selected mainline, expected
inverse effect and the native `git revert` command. For a task of an archived
spec (`phase: archive` in step 2's status), say also that the spec goes back to `plans/`. Put a decision sheet ([specs-develop/questions.md](.agents/quenching/references/specs-develop/questions.md) §1; A confirm, B decline) for confirmation of
that exact new commit, and end the turn. Spec records, task checkboxes and remote refs stay untouched until the confirmation. **Done when:** the human confirms or declines the exact revert.

### 5. Create and verify the compensating commit

For a normal commit, run `git revert <target> --no-edit`; for a merge, run
`git revert -m <mainline> <target> --no-edit`. Without the flag, a terminal opens an editor. Keep hooks enabled. If Git reports a conflict, stop
immediately, preserve its state and message, and leave `git revert --continue` or `git revert --abort`
as the human's recovery choice. On success, read `git rev-parse HEAD`
and `git show --stat --summary HEAD`. If the input resolved through `spec:<id> task:<id>`, only after
that new revert commit is verified, run:

```text
specs_write(verb="task", spec=<id>, action="uncheck", task=<task>, reason="reverted by <new-revert-sha>")
```

On an archived spec, then bring it back, or the reopened task stays where no queue shows it:

```text
specs_write(verb="promote", spec=<id>, to="plans")
```

The first write removes the task's stale `subject:`/`commit:` anchor and records the reason
in `## Discoveries`. The second moves the records of the previous delivery (`outcome`, `branch`, `pr`,
`merge`) from the frontmatter to `## Discoveries` (only `outcome` when the merge is not proven), and
refuses, naming the line to correct, when one
of them cannot be read. If either write fails, report the backend failure and which of the two landed;
do not claim the spec is reopened. A direct `commit:<ref>` revert has no task record to update. **Done when:**
the new revert SHA and subject are verified and, when applicable, the task reopening is confirmed,
the spec is in `plans/`, or the conflict/failure is reported without a recovery action.

### 6. Report the boundary

State the original target, new revert commit, branch, whether a mainline was used, files affected,
and, for a task selector, the `--uncheck --reason` write to `## Discoveries`. When the spec came back from
the archive, say so, name the records the second write reports in `retired`, and repeat its `next`.
Over a proven merge, the redone work goes on a new branch, recorded before the first commit, and archives
only after its own merge; with nothing to redo, the open task is checked or descoped and
`promote` is the next step, naming whatever is still missing. Over an unproven one, the work resumes on the branch already recorded. For a direct commit selector, state that no spec record was selected. No remote was changed; name
`/quenching-git push` as a later human action. **Done when:** the compensating
commit or the unchanged conflict state is fully reported.

### The whole spec — `spec:<id>` under the integration flow

Runs instead of steps 1 to 6, over the same rules on conflicts, hooks and history.

**Resolve.** `git_read(verb="base")`: `flow: trunk` → stop, a trunk has no integration branch to
leave; name `commit:<ref>`. Then fetch both long branches and read what the integration carries:
```text
git_write(verb="refresh", base=<base>)
git_write(verb="refresh", base=<releaseBranch>)
git_read(verb="inventory")   # specs[{spec, merges[{sha, pr}], promotedCommits, paths, probableDependencies, doubts}], doubtful, reverted
```
The targets are every `merges[].sha` of the row whose `spec` is `<id>`, newest first, in `specs` or, for a
spec that came back after a revert, in `reverted`. A row in `doubtful`, or with `doubts`, → stop and report its `remedy`: whether part of it is on the
primary is a person's to say. No such row → stop: it is already on the primary, or never entered. `promotedCommits` not empty →
stop too: part of it is on the primary, and a revert on the integration alone splits the two.

**List the dependents.** Every other row whose `probableDependencies` names `<id>`, with the shared
`paths`, and every listed spec whose `dependsOn` (`specs_read(verb="status", spec=<other>)`) does.

**Ask once.** The decision sheet of step 4 (A confirm, B decline) shows the merges and their files, the dependents by id or
"none", the branch and the PR base, and ends the turn; a sub-agent returns `STATE: blocked` with
`NOTE: needs-human:` carrying it. Dependents are confirmed by name: the PR breaks them until they are
reverted or adapted, and this flow never adds one on its own.

**Revert on a branch of the integration.** The name follows `gitConventions.branchName`
(`git_read(verb="conventions")`) with the handle `revert-<handle>`, else `revert/<id>`:
```text
git_write(verb="worktree_acquire", branch=<branch>, base=<base>, session=<session>)   # no spec=: its `branch` record is the delivery's
```
In the returned `path`, for each target, newest first: `git revert -m 1 <merge> --no-edit`. A
conflict stops as in step 5; `nothing to commit` on a spec that came back means an earlier revert
already undid that merge: go on to the next.

**Record, then publish.** Record the decision before the PR, with
`specs_write(verb="record", spec=<id>, name="integrationDecision", fields={"decision": "revert", "by": "human", "date": "<today>"})`,
so the age alert stops while the PR waits; then:
```text
git_external(verb="push", branch=<branch>)
git_external(verb="pr_create", base=<base>, head=<branch>, title="Revert spec <id>: <title>", body="<merges reverted, dependents, reason>")
```
No `spec=` on the PR: it would replace the delivery's `pr` record. The PR merges as any PR into the
integration branch, never from here. Report the merges, the branch, the URL and the dependents, and two follow-ups: a PR
closed unmerged needs a new `integrationDecision`, and work that returns starts by reverting the
revert commit, because git takes the old merge as already applied. **Done when:** the PR is open and
the decision recorded, or the stop is reported with nothing published.

## Invariants

- Create a new revert commit; never erase, amend, reset, rebase, force-push or alter the original.
- Require a clean tree, attached current branch, unique target and explicit mainline for merges.
- Never resolve a conflict, alter an unrelated spec, or change remote state in this command, except
  the confirmed branch and PR of §The whole spec, which never touch a long branch directly. For a
  confirmed `spec:<id> task:<id>` selector, reopening that exact task with `specs_write(verb="task", action="uncheck",
  reason=…)`, and returning an archived spec to `plans/`, is the required post-revert bookkeeping, and
  happens only after the revert commit.
- Preserve Git's own failure and conflict output; never infer a successful revert from a changed file.
