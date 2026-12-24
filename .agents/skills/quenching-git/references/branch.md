---
allowed-tools: Bash(cq git base:*), Bash(cq git conventions:*), Bash(cq git specs:*), Bash(cq git state:*), Bash(cq git worktree acquire:*), Bash(cq git worktree add:*), Bash(cq specs config:*), Bash(cq specs status:*), Bash(cq components read:*), Read, AskUserQuestion
---

# /quenching-git branch — take isolation before writing code

**Input**: `$ARGUMENTS` — optionally a spec id (stamps that spec's `branch:` record and its
`quenching-specs:` marking) or a short name for standalone work with no spec behind it. Omitted →
ask what the isolation is for.

Cuts a **worktree** before the first line of code, unasked; a plain branch only when the human asks
for it. The mechanics — names, `worktreeSetup`, `sharedPaths` and the two records a taken isolation
leaves behind — are owned by [git/isolation.md](.agents/quenching/references/git/isolation.md); this
command is its standalone entry point for a caller with no build loop of its own.

**Grants.** `allowed-tools` holds only the `cq` verbs a caller that holds no `Skill` also holds. `git checkout -b` and the `specs_write(verb="record")` stamps go through the normal permission prompt. The declared `worktreeSetup` runs inside `git_write(verb="worktree_add")`: the declaration in the target's tracked configuration is the consent ([git/isolation.md](.agents/quenching/references/git/isolation.md)).

## Workflow

Each long step is a file of its own: load it whole when the step begins, with the client's file
reader (`Read`). Its `Done when:` stays here.

### 1. Load the rules and the state in one read
Run it from [step 1](.agents/skills/quenching-git/references/branch-stages/step-1-load-the-rules-and-the-state-in.md), read whole.

**Done when:** the rules are loaded, the tree is confirmed clean or its dirty paths were named
as staying behind, and the base branch is resolved.

### 2. Resolve the ID, when one was given
`$ARGUMENTS` naming a spec → `specs_read(verb="status", spec=<id>)` and read its `records.branch`.
Already stamped → `git_read(verb="state", spec=<id>)`: `isolation.own` → report it (`base`,
`work`) and **stop**; `why: record-unseen` → `git fetch origin` once and ask again, still unseen →
stop with `needs-human` (isolation.md, loaded in step 1); else continue to the cut with `work` as the branch name. No record → continue to the cut below, carrying the ID through
to step 4. `$ARGUMENTS` naming no spec (or empty) → continue with no ID; nothing gets stamped in
step 4, only the worktree itself. **Done when:** the ID (or its absence) and any
existing `branch:` record are resolved.

### 3. Take the worktree — with nothing to ask
Run it from [step 3](.agents/skills/quenching-git/references/branch-stages/step-3-take-the-worktree.md), read whole.

**Done when:** the form is resolved — Worktree by
default, Branch only on an explicit request — or the run stops on a git error.

### 4. Take a slot, run the setup, and stamp
Run it from [step 4](.agents/skills/quenching-git/references/branch-stages/step-4-take-a-slot.md), read whole.

**Done when:** the worktree (or the requested branch) exists on disk, the setup ran and was reported
(worktree only), and — with an ID — `branch:` and the `quenching-specs:` marking are stamped.

### 5. Report
State the form taken, the branch name and **which layer governed it**, the worktree path, the setup's
result (if run), and what was stamped. Under an authorized cut, also state the dirty paths that
stayed in the base — the round reports them, and nothing of them is in the worktree.
**Done when:** the summary names every fact step 4 produced.

## Invariants

- Never isolate over a dirty tree, except a worktree cut from `origin/<base>`, authorized or
  leaving another spec's branch behind: there
  the dirty paths are named, reported as staying in the base, and never enter the new worktree. The
  Branch form in a dirty checkout is always a refusal.
- **Take a worktree by default, unasked.** No decision sheet on the form, no offer, and no sniffing
  the target repo to pick something else; a plain branch only when the human asks for it in the
  run's own words.
- Never fall back to a branch or the base after a failed `git worktree add` — report the failure and
  stop.
- Never leave the work on the base — no form of the isolation commits there.
- Never install `docs/standards/git/**` into the target, and never write `gitConventions` into its
  `.agents/quenching.json`; a repo's own conventions are read, never written, by this command.
