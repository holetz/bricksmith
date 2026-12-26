# /quenching-specs execute — 2. Take the tree, the isolation and the state in one read

Loaded only when this step runs; the flow index is [execute.md](.agents/skills/quenching-specs/references/execute.md).

**The precondition comes first.** Load the rule that binds this step:

```text
components_read(verb="read", path=".agents/quenching/references/specs-execute/execution.md", sections=["§The precondition"])
```

The rest of this step is read in one call — the post-merge close, the tree, the isolation ref, the spec's state and the environment probe:

```text
specs_write(verb="reconcile", write=true)   # archives merged specs that pass promote's gate
specs_read(verb="status", spec=<id>)
specs_read(verb="config", fields=["hooks", "worktreeSetup", "sharedPaths"])
git_read(verb="base")   # `base`, `flow`, `releaseBranch` — exit 2 is a declared flow that cannot resolve
git_read(verb="state", spec=<id>)   # `branch`, `isolation`
```

```bash
git status --porcelain
git branch --list "*/<id>-*"
git branch --show-current
git worktree list
# and the hook probe of 2b, in this same turn
```

**A `notes` block in that `status`:** read it before any code —
`components_read(verb="read", path=".agents/quenching/references/specs-develop/notes.md", sections=["§Replies bind the work"])`.

`git status --porcelain` non-empty on the base, or with `isolation.own` → first compare every path with the next open task's `files:`
(`specs_read(verb="next")`) plus the deploy's mirrors and manifest: all inside → **adopt the diff
as that task's interrupted attempt** and go on, per
[execution.md](.agents/quenching/references/specs-execute/execution.md)
§The precondition (the `decision:` line, the task's `verify:`, no WIP commit, no question). One path
outside → **refuse to start**, per the same section. Offer to commit or stash.

**Reserve the build before any isolation** (only the build reserves; `/docs/standards/workflows/spec-claims.md` where the repo keeps it):

```text
specs_external(verb="claim_acquire", claim_id=<id>)
```

Exit 0 → the lease is this machine's for `shared.autonomy.claimMinutes` (45), a re-acquire by the
same machine in another session included. Exit 1 `held` → another machine is building it: **stop**
with `held-by: <heldBy.holder> until <heldBy.expires>`, cut and write nothing. Taking a live lease (the `take` verb of `.agents/quenching/bin/cq specs claim`, run on `"<id>"`) is the human's call, asked on a decision sheet and recorded with `specs_write(verb="discover", spec=<id>, text="lease taken from <holder>")`; a sub-agent returns `STATE: blocked` with `NOTE: needs-human: held-by: <holder>`. Exit 1 `waits-step` → the spec waits for a human step (`waitsFor`: name, owner, due): **stop**, cut and write nothing, and name each one; a sub-agent returns `STATE: blocked` with `NOTE: needs-human: waits-step: <name>, <owner>, <due>`. Closing it is the person's (`step-set <step> --done "<result>"`), and an agent writes it only as the person's literal answer in this conversation (`by="human-in-context"`). Exit 2 (git could not answer) → report it and build without a reservation.

**A `done` step in `status.steps`** carries a `result`: it binds the build as an answered decision.

**Then check isolation before offering.** `isolation.own` → the spec **is** isolated: carry on
here. Otherwise leave this checkout and its dirty paths as they stand. `why: record-unseen` →
[git/isolation.md](.agents/quenching/references/git/isolation.md) §Isolation happens on the way into a build
first. The work ref is the `branch`
record's `work`, else the `<prefix>/<id>-…` ref already listed; checked out in another worktree, it
is being built there — name where, and stop.

**Resolve the base branch next**: the spec's own `branch.base` record, when one already exists;
else the `base` that `git_read(verb="base")` returned above — the declared
`shared.git.integrationBranch`, else `origin/HEAD → init.defaultBranch → main`. Its exit 2
(`git-flow-collision`, `git-flow-branch-missing`) stops the build before any cut, with the
payload's `remedy`. A work ref named `hotfix/<id>-…` under `flow: integration` resolves to
`releaseBranch` instead: the prefix marks the hotfix, cut from the primary and merged into it.

**Own with no `branch` record → stamp this branch.** Show the inference first
(`base: main — inferred; this branch was not cut by this command`):

```text
specs_write(verb="record", spec=<id>, name="branch", fields={"base": "<resolved base>", "work": "<current branch>"})
```

**A `hotfix/` branch is checked before it is adopted**, under `flow: integration`:

```text
git_read(verb="hotfix_checks", root="<this checkout>")   # `branchType`, `carriesIntegration`
```

`carriesIntegration: true` → it was cut from the integration branch, and its PR would carry that
branch to the primary: **refuse**, stamp nothing, and name the remedy, a `hotfix/` branch cut again
from `origin/<releaseBranch>` with only the fix's commits. `null` (git could not tell) → fetch the
two branches and ask again; still `null` is the same refusal. `false` → stamp `base` as
`<releaseBranch>`.

**Not own, with the work ref alive → take a slot over it, unasked, never a second branch.** `git_write(verb="worktree_acquire", branch=<work ref>, base=<base>, spec=<id>)`
switches a free slot (or a new one under `shared.worktreeSlots.max`) to the work ref, links the
declared shared paths and runs the declared `worktreeSetup` (displayed verbatim) inside it. A ref already checked out in a slot returns that slot. A `branch` record that already names the ref is left as it is; without one the verb stamps it. At the ceiling the verb refuses `git-worktree-slots-full` with each holder named: wait with `--wait`, and on `git-worktree-slots-timeout` stop and tell the human.

**Not own, with no work ref → hand off to `/quenching-git branch`**, which
cuts the worktree from the remote base (its cost stated, `worktreeSetup`, the `branch:` record and
the branch's `quenching-specs:` marking). It is a worktree by default; a plain branch only when this run's input asked for one in the human's own words. It is a `Skill` call:

```
Skill("quenching-git", "branch <id>")
```

When it returns, re-read the state it left:

```text
specs_read(verb="status", spec=<id>)
```

`branch.work` now set → the worktree was cut; continue the loop from the returned worktree checkout,
never from the base checkout — and carry that path on every command of the loop (`cd <worktree> && …` in the same call, `git -C <worktree>`, `root=<worktree>` on every `quenching` tool), because the harness may return the shell cwd to the base checkout after each command. No record at all → the git command failed (a name taken, a dirty path, a locked worktree) and nothing was stamped: report it verbatim and stop, with no fallback to a branch or the base.

Not a git repo → stop before writing: the task/commit contract requires Git.

**2b. Probe the environment before writing any code** (a hook wired in `.claude/settings.json` whose script is gone fails every commit): probe once, in the same call as the reads above, per [execution.md](.agents/quenching/references/specs-execute/execution.md)
§The hook probe. Anything other than `none` → report the hook and the missing path before the first task and let the human decide.

**2c. On a resume, re-run the last checked task's `verify:` before any code.** A resume is a
`status` with at least one task checked. Take the last checked task and run its `verify:` (the
`## Validation` command when it has none) from its declared `cwd:`, in the same checkout the run
builds in. Green → go on to step 3. Red → **stop**: report the task, the command and its output
and write nothing, until the cause is classified. Reproduce the failure in the base worktree
(`.quenching/red`): it reproduces there → pre-existing, and the route of **5i** applies; it does not →
the regression belongs to the task that caused it, not to the conclude gate, and nothing is fixed
here. Then, on a clean tree, commits after that task's `commit:` naming the next open task are its
committed attempt: close it per
[execution.md](.agents/quenching/references/specs-execute/execution.md) §The precondition, never
by amend or reset. Nothing checked yet → run the baseline once, before any code, scoped: only the first task's `files:` tests, else the narrowest `## Validation` command; never `--affected` (an empty diff runs the whole suite) and never its whole `verify:` (the post-code `verify:` runs it whole), skipping a command that spends billed sessions and saying so in the report. A red there is the base's by construction (clean tree, setup already run): route **5i** directly, no `.quenching/red` worktree — unless it only names code this task itself will create, which is the task's own RED.

**Done when:** the tree is clean or its diff was adopted as the next task's interrupted attempt, the build is reserved (or stopped `held-by:` or `waits-step:`, or reported
unreserved on exit 2), the worktree (or the requested branch) has been taken or found
already held, any unresolved hook has been reported, and a resume's last checked task still
verifies.
