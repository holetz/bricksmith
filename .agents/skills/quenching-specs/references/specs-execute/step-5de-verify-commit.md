# /quenching-specs execute — step 5 d–e

Loaded only when this sub-step runs, together with the step 5 loop in [step-5-implement-tasks.md](.agents/skills/quenching-specs/references/specs-execute/step-5-implement-tasks.md); the flow index is [execute.md](.agents/skills/quenching-specs/references/execute.md).

d. **On the first pass through 5d–5e, load the rules the chain runs under — once, never per
   task.** The verification policy, the validation loop, the self-review, and the commit's hard rules;
   then the git conventions that name the subject — one call per file:

   ```text
   components_read(verb="read", path=".agents/quenching/references/specs-execute/execution.md", sections=["§The verification policy", "§The validation loop", "§The diff self-review", "§The commit"])
   components_read(verb="read", path=".agents/quenching/references/git/conventions.md", sections=["§The declared-directive layer", "§The read-if-present rule"])
   git_read(verb="conventions")
   components_read(verb="read", path=".agents/quenching/references/git/commit.md", sections=["§Commit messages", "§The subject is the anchor"])
   components_read(verb="read", path=".agents/quenching/references/git/isolation.md", sections=["§Marking the branch with the specs it built"])
   ```

   **Self-review the task's diff** on the four items — reuse · useless defense · obvious comment ·
   dead code — and fix what it finds, on the written diff, *before* the chain below, so what the
   chain commits is already the reviewed version.

e. **Then verify, commit and tick the spec task as ONE chained call.**
   The subject is the one the declared-directive layer's table and
   [commit.md](.agents/quenching/references/git/commit.md) §Commit messages
   §The subject is the anchor name, resolved from what 5d already loaded — never reload
   `/quenching-git commit` per task. `--path` names each declared file:

   ```bash
   cd <worktree> && set -o pipefail && <the task's verify:> \
     && .agents/quenching/bin/cq git commit --path <file> --subject "<subject>" --spec <id> --task <t> --renew   # cli: flag (--renew), chained to the verify
   ```

   With no shell: `git_write(verb="commit", paths=[…], subject="<subject>", spec=<id>, task=<t>, root="<worktree>")`, then `specs_external(verb="claim_renew", claim_id=<id>)`.

   **The `verify:` runs with no pipe, or under `set -o pipefail`:** the exit that gates the chain is
   the command's own, never a `tail` or `head` stage's; shorten the output when reading it. A
   declared pipe without `pipefail` is `sp-verify-pipe-masked`. A gating pipe ends in
   `grep … >/dev/null`, never `grep -q` (`sp-verify-pipe-early-close`).

   Any failure stops the operation. `reason: tick-failed` keeps the commit: run the payload's
   `retry`, never the commit again. Run `verify:` only
   when the spec's declared policy says this task is a gate ([execution.md](.agents/quenching/references/specs-execute/execution.md)
   §The verification policy); otherwise the chain starts at the commit. A task with
   **no `files:` declared** — the line absent, or `files: []` — has no diff to commit, so its
   chain *ends* at `specs_write(verb="task", spec=<id>, action="check", task=<t>)` and
   `claim_renew`. **A task that runs generators writes files, so it declares their outputs in `files:`**; with `files: []` the spec-verifier fails the scope of whatever it wrote. A `branch:` record also gets the branch marked, per the rule loaded in 5d.

   **The reservation:** renewed or `reason: absent` (none taken in step 2) → go on; a git error → report it and go on.
   `reason: not-holder` → another machine took the lease: **stop** with `held-by: <holder>`, the
   commit already made kept.

   **A `verify:` that regenerates files to inspect** (evidence images): run it once, inspect,
   commit without rerunning, then `specs_write(verb="discover", spec=<id>, text="decision: <task> staged from the passing verify run — <what was inspected>")`.
