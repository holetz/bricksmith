---
allowed-tools: Bash(cq:*), Bash(cq.cmd:*), Bash, Read, Glob, Grep, Write, Edit, AskUserQuestion, Task, Skill
---

# /quenching-specs execute — build one spec, one task at a time

**Input**: `$ARGUMENTS` — optionally a spec id. Omitted → infer from the conversation, or
auto-select when exactly one spec is under way; vague or ambiguous → prompt.

Builds the `## Tasks` of ONE spec: writing each task, verifying it under the spec's declared
policy, reviewing its diff, committing it alone, and recording the spec task after that commit.

**This command stops at the last commit**; the rest is `/quenching-specs conclude`'s.

`Bash` is unrestricted: the verification and Git commands are resolved from the live spec. The
commit and tick are one `cq git commit` call (step 5e). <!-- cli: flag -->

## Resolving the tool

Resolve `cq` (`components_read(verb="read")` is the section reader every `§X` citation in this body resolves through)
per [align/tool-resolution.md](.agents/quenching/references/align/tool-resolution.md)
§Resolving the tool; branch on the **exit code** (0 ok · 1 findings · 2 refusal) and the `--json`.

## Workflow

**Stopping on an unbuildable task, even before the claim?** Before answering, run
`specs_write(verb="discover", spec=<id>, text="blocked: <why>")`; no claim or worktree needed.
The line holds the spec in `waiting` and `next` until a person answers and
`specs_write(verb="discover", spec=<id>, text="unblocked: <what was decided>")` records it. Checking
a task does not close it.

### 1. Select the spec
Run it from [step-1-select-the-spec.md](.agents/skills/quenching-specs/references/specs-execute/step-1-select-the-spec.md) — read that file whole when this step starts, and not before.
**Done when:** one spec is resolved.

### 2. Take the tree, the isolation and the state in one read
Run it from [step-2-tree-isolation-state.md](.agents/skills/quenching-specs/references/specs-execute/step-2-tree-isolation-state.md) — read that file whole when this step starts, and not before.
**Done when:** the tree is clean, the build is reserved (or stopped `held-by:`, or reported
unreserved on exit 2), the worktree (or the requested branch) has been taken or found
already held, any unresolved hook has been reported, and a resume's last checked task still
verifies.

### 3. Settle the approval, off the state step 2 already read
Run it from [step-3-settle-the-approval.md](.agents/skills/quenching-specs/references/specs-execute/step-3-settle-the-approval.md) — read that file whole when this step starts, and not before.
**Done when:** the state is in hand, `approved` is settled, and any warning has been surfaced once.

### 4. Read what the tasks must satisfy
Run it from [step-4-read-what-tasks-satisfy.md](.agents/skills/quenching-specs/references/specs-execute/step-4-read-what-tasks-satisfy.md) — read that file whole when this step starts, and not before.
**Done when:** the spec's sections and the declared binding standards are read.

### 5. Implement tasks — loop until done or blocked
Run it from [step-5-implement-tasks.md](.agents/skills/quenching-specs/references/specs-execute/step-5-implement-tasks.md) — read that file whole when this step starts, and not before.
**Done when:** every task is `- [x]` or `- [!]`, or the run pauses with the reason stated.

### 6. Refresh `## Handoff` on four events
Run it from [step-6-refresh-handoff.md](.agents/skills/quenching-specs/references/specs-execute/step-6-refresh-handoff.md) — read that file whole when this step starts, and not before.
**Done when:** the global block and the current section's `## Handoff` block describe the tree as
it stands after the run's last commit.

### 7. Report, and hand off
Run it from [step-7-report-and-hand-off.md](.agents/skills/quenching-specs/references/specs-execute/step-7-report-and-hand-off.md) — read that file whole when this step starts, and not before.
**Done when:** the summary is shown and the hand-off has been offered or declined.

## Output during the loop

Progress as it happens; the mold governs step 7. Its glyphs
are §The report mold's, and mean the same. The banner prints plain text, and only the mold's own header line opens with a `##` that
carries the ID:

```
Building: <id>

Task 3/7 — 3.2 <task title>
  files: src/middleware/auth.ts, src/config/limits.ts
✓ self-review: clean
✓ chain: verify && commit
    verify: pnpm test middleware/ — passed
    checked 3.2 (subject: plan/<id>-<handle>: 3.2 <task title>)
    committed a1b2c3d — subject matches
```

## Hard rules

Every way a build ships a lie with a green checkbox is enumerated in
execution.md §The commit (loaded by step 5d), and
each is absolute. Three have a silent and permanent failure:

- **The `verify:` command, the test and the assertion stay as written**: when one fails, change the code, or report the task blocked; a skipped, `xfail`ed or deleted test is a lie.
- **An earlier task's commit stays as committed**: a mistake is fixed by a new commit, and the branch is pushed without force.
- **A checkbox is ticked for work that was verified.** The spec task is ticked after
  the task was verified, self-reviewed and committed. If nothing could verify it, say so in the
  report.

## Invariants

- Require a clean tree before the first code change; **isolated means this checkout is ON the work
  ref**: where it is not, cut a worktree over a live ref
  or hand off to `/quenching-git branch` to cut one. The worktree is the default and is taken
  unasked; a plain branch when the run's input asked for it.
- Drive off `specs_read(verb="status")` / `next` / `task` and their exit codes: read each path from them, take the next task from `next`, and tick `- [ ]` / `- [x]` through `task`.
- Verify per the spec's **declared** policy; the policy, not the build, decides when to test.
- Tick each spec task **after** its commit succeeds, with the subject and sha that commit
  carried. A failed spec write leaves the commit preserved and the task unchecked for
  a retry.
- The spec task is the one record written after the commit it describes; it carries that commit's subject and sha, and a section close needs no history rewrite or anchor repair.
- A missing `approved` is asked inline and stamped with `specs_write(verb="record")` (the frontmatter stays as it is). Under `autonomous` it is a real block.
- Stamp `branch:` once the work ref is resolved, taken or declined (`work` then equals `base`),
  through `specs_write(verb="record")`.
- Write the `/docs/` a task explicitly names. Emergent findings are one `specs_write(verb="discover")`
  line. A pre-existing error is the
  exception (5i): a declared `[fix-preexistente]` task, or a captured spec resolved `promoted: <id>`.
- Delegate an executor under
  execution-delegation.md §Delegating an executor (loaded by step 5b) (declares `files:`, touches no `/docs/`, pinned to the session model —
  `haiku` only on a task `specs_read(verb="estimate", task=…)` reports `smallTierEligible`), and run two tasks in parallel when `specs_read(verb="parallel")` reports the `[P]`
  group eligible.
- Keep changes minimal and scoped to each task; pause on errors, blockers, or unclear requirements.
- **Route other durable learning to its OKF home**: an insight worth keeping beyond this spec is offered through `/quenching-knowledge learn` / `/quenching-knowledge add` / `/quenching-knowledge define`.
