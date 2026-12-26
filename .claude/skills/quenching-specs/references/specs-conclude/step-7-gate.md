# /quenching-specs conclude — step 7: Prove the gate green, then hand off

**Doctrine of this step.** An abandoned spec's branch is offered for deletion and never handed off toward a merge: offer to keep or delete it, default keep. This is the one branch-disposal decision that stays inline here; framed per
[specs-conclude/abandoned.md](.agents/quenching/references/specs-conclude/abandoned.md)
§The branch-delete offer, informed rather than defensive.

**Resuming.** The gate is a verdict on the tree as it stands now: re-run it; a green run from before the last commit proves nothing.
**Under `autonomous`.** Branch behind its base: the base merged in (`git merge --no-edit
origin/<base>`, never a rebase), then the gate; a conflict only in the deployed surface, inside a
generated zone or union-only in an OKF `index.md` listing is resolved mechanically (regenerated, or
unioned); any other conflict → `git merge --abort` and
`needs-human` with the paths. An inconclusive check → `needs-human`, the check named. The abandoned
branch-delete offer → keep, recorded in the report. A red gate is `STATE: failed`, never a question
— unless the red is a pre-existing error (below). For a `done` outcome this step opens the PR
itself; for `abandoned` there is no handoff to make.

After step 5 no authored content is committed: step 6 writes only the spec store, and this step's own writes are the base merge, a `[fix-preexistente]` commit and the PR.

**First the gate: re-run what the repo's `## Validation` names, at the scope set below, on the WORK BRANCH, before
merging.** Run it from the checkout that carries the work. **One closing gate per spec:** under `autonomous` the branch takes the base (the merge below) before this run, so the gate runs once over the merged tree, and again only after a `[fix-preexistente]` commit. Execute does not run it, so this is the only run; the reviewer and the verifier read its `GATE_EXIT` and the CI run. Where §The CI as the closing gate (below) holds, the PR's check replaces this run.

**A failing check stops the handoff.** Report which check failed and what it printed, leave the branch unmerged, and let the human fix it there; then this command is re-run.

**A red that is not this spec's has its own route**, per `/docs/standards/workflows/task-execution.md`
§Pre-existing errors: reproduce it in the base worktree (`.quenching/red`, removed before returning).
No reproduction → it is the branch's own and the paragraph above applies. Reproduced and contained (the four criteria together: cause diagnosed and reproduced on the base, few files without a contract change, an existing verification proves it, no human decision) → the fix is the one commit allowed here, declared as a `[fix-preexistente]` task (`files:` and `verify:`) so the verifier reads it as scope,
and the gate runs again. Otherwise capture it now with `specs_write(verb="create")` (`## Problem` plus
cause, reproduction, files), record `promoted: <id>` in `## Discoveries`, and stop `STATE: failed` (under
`autonomous`, `needs-human:` naming that spec): the red stays a FAIL, the PR names it and the merge
waits for the captured spec. Skipping, `xfail`, suppressing a test or editing a `verify:` is never the fix.

**The gate grades the branch, so the branch must already carry the base.** If the base moved since
the branch was cut, a green gate says nothing about the merged tree:

```bash
if git remote get-url origin >/dev/null 2>&1; then
  git fetch origin <base> && git rev-list --count <branch.work>..origin/<base>
else
  git rev-list --count <branch.work>..<base>     # NO-REMOTE: the local base is the only one
fi                                                     # commits on the base the branch does not have
```

Count against `origin/<base>` wherever `origin` exists: a PR merged through `gh` moves no local ref. A fetch error is reported and stops the handoff.

Non-zero → say so and stop before the gate, naming the count; bringing the branch up to date is the human's call (merging the base in, or `/quenching-git sync`'s rebase).

**Under `autonomous` the answer is the merge, taken before the gate.** Run the count first; non-zero, run `git merge --no-edit origin/<base>` (a merge, so the task shas stay ancestors and the spec-verifier's check 7 accepts them) and only then the gate, once, over the merged tree. A conflict only in
the deployed surface (`.agents/quenching/**`, `.claude/skills/**`, `.agents/.quenching-deploy.json`)
is mechanical: take the base's side (`git checkout-index --stage=3 -f -- <path>`, `git add <path>`), then
**regenerate before concluding the merge** — `cq deploy --target . --write` — `git add` what it
rewrote, and conclude the merge. A manifest taken from the base alone loses the branch's entries.
The `--write` may refuse with `ct-deploy-unowned` and a `conflicts` list when the branch created generated files the base's manifest does not own. Delete exactly the listed paths the branch added
(`git diff --name-only --diff-filter=A origin/<base>...HEAD`) — the `--write` recreates them and the
regenerated manifest owns them — then run the `--write` again. A listed path the branch did not add
is authored text: `git merge --abort` and `needs-human` with the paths.
Then `cq deploy --target . --check` exits 0.

A conflict only inside a generated zone is mechanical too. There are three zones, each with its owner verb, run with
`root="<worktree>"`: the proof layer README (`quenching-proof-readme`, `proof_write(verb="readme", write=true)`), the operations
registry (`quenching-ops-registry`, `ops_write(verb="registry", write=true)`) and `standards/index.md` (`BEGIN GENERATED`,
`knowledge_write(verb="listing", write=true)`). It holds only where every conflict marker of the file
sits between the zone's delimiters (`…-start` / `…-end`, or `BEGIN` / `END`): a marker outside them is a conflict
in authored text. Resolve only the conflicting hunks, never the whole file, so what merged cleanly
outside the zone survives: write the stages to scratch files (`git show :1:<path>`, `:2:`, `:3:`),
run `git merge-file --theirs <ours> <base> <theirs>`, copy the result over `<path>`, then run the
zone's owner verb **before** `cq deploy --target . --write`, which mirrors
the README, and `git add` what they rewrote. Then the owner's `--check` and `cq deploy --target .
--check` exit 0. Any marker outside a zone, or a zone with no owner verb → `git merge --abort`
and `needs-human` naming the paths.

A union-only conflict in an OKF `index.md` listing is mechanical too (the listing is hand-written, per `knowledge-add/homes.md` §Updating `index.md`, with no owner verb). It holds only where every conflict hunk of the file is a run of listing
lines (`* [<title>](<path>.md) — <description>` or `- [...](...)`), and each side, diffed against
the base stage `:1:`, only added lines (`git diff --no-index --numstat`: zero deletions on both).
Write the stages to scratch files as above, run `git merge-file --union <ours> <base> <theirs>`
and copy the result over `<path>`; where the base run was sorted, keep it sorted by placing the
added lines in order, never moving a line the merge did not touch. Then check that every relative
link of the merged run resolves to an existing file in the merged tree, `git add <path>`, and
conclude the merge. A changed or removed base line, a marker outside the listing run or a link that
does not resolve → `git merge --abort` and `needs-human` naming the paths. A generated zone of
`standards/index.md` keeps its owner-verb route above.

**A spec whose `branch.base` is the primary takes the full gate.** Under `flow: integration`
(`git_read(verb="base")`) with `branch.base` equal to `releaseBranch`, a hotfix, run the gate on its
full scope, never the affected one, whatever scope is declared: the merge into the primary
follows `shared.ci.enforce` and accepts only a `full` gate record. With the gate green and before
the PR, read the target's preflight:

```text
git_read(verb="hotfix_checks", root="<worktree>")   # `checks[{run, matched}]`, `malformed`, `carriesIntegration`
```

Announce each `run` of `checks` with the paths that matched, and run it yourself, under this
session's own permissions, before opening the PR: `cq` lists the commands and never executes them. A
command that fails, or that this session may not run, stops the handoff like a failing check, the
command named (`autonomous`: `needs-human`). `malformed` entries are reported. `carriesIntegration`
other than `false` stops too: the PR would take the integration branch's commits to the primary.

**An inconclusive result is not a green one.** A check that cannot tell "failed" from "could not be measured" has returned no verdict: say which it was and ask (`autonomous`: `needs-human`). Where the repo keeps `/docs/standards/quality/surface-verification.md`, its §The five
preconditions a check must satisfy is where that distinction is defined for the command surface.

**Run the scope the diff justifies.** A check with a `--only`-style selector gets the subset this branch can break, because a harness that spawns agent sessions bills for each. Follow the scope the target's harness declares for closing a spec, else `## Validation`'s; when neither names one, run what it says and report the cost as a finding worth a selector.

The gate passed — the branch is reviewed, distilled, its `## Outcome` written, and proven. For a `done` outcome,
read the complexity from the status payload in hand. **Under `autonomous` the run opens the PR itself, whatever the complexity**: the same verb the `low` path chains, with `autonomous` as the human's pre-answer to its confirmation.

```text
Skill("quenching-git", "pr-create <id> autonomous")
```

`/quenching-git pr-create <id> autonomous` owns its own push, confirmation and `pr` record;
report the url it stamps on `PR:`; `/quenching-git merge` is not invoked from here. **Outside `autonomous`, `low` chains the provider handoff
now:**

```text
Skill("quenching-git", "pr-create <id>")
```

**For `medium`, `high` and `xhigh`, do not invoke it: name the handoff and stop:**

Use the provider configuration read in step 1 to name the next command: `/quenching-git pr-create` when the provider supports the PR route, otherwise `/quenching-git merge`. Name the branch and the base so the recommendation is copy-pasteable; the human picks. Add one line: once the merge lands, `/quenching-specs conclude <id>` archives the spec and releases its worktree (step 8). For an `abandoned` outcome, skip this handoff and
follow the branch-disposal path below.

For `abandoned`, do not remove any worktree; make the branch-delete offer per
[specs-conclude/abandoned.md](.agents/quenching/references/specs-conclude/abandoned.md)
§The branch-delete offer, informed rather than defensive, default **keep** (taken unasked under
`autonomous`), and record the choice and fate in the report.

**Release the reservation once the build is over** — after the handoff above (`done`: the PR
opened or the handoff named) and after the `abandoned` archive of step 4:
`specs_external(verb="claim_release", claim_id=<id>)`. `released: false` with `reason: absent` is fine;
`not-holder` is reported and left to expire, never taken; exit 2 is reported. A red gate keeps
the lease: the build is not over. The reconcile deletes whatever lease a terminal spec still holds.

## The CI as the closing gate

The one home of this rule; other surfaces cite it. It holds only when all of:

- the target's harness (`AGENTS.md`) or the spec's `## Validation` names the PR check that runs the repository gate on the head merged into its base;
- on Azure, where `results` names a build policy by its own display name, the name is not `Build`, which names no pipeline; two policies with one name carry their `policy` id there, and each entry of the gate's name must pass;
- this step opens the PR itself (`autonomous`, or the `low` chain);
- the spec is not a hotfix, whose full-scope gate above stays local.

Then, instead of the local gate: over the base-carrying branch run every task's `verify:` and the repository's static checks (lint, generated-surface and citation checks), open the PR, and wait in the foreground, up to 30 minutes, until `git_read(verb="pr_view", number=<n>)` reports the pushed `HEAD` as `headSha` and `git_read(verb="pr_checks", url=<url>)` leaves `pending` (`none` right after a push is re-read for a few minutes). The named check is judged by its own `results` entries, never by `state` alone.

- `state` `green` and every entry of the named check `pass`: report `GATE: ci <headSha> success` and `GATE_EXIT: not-run`, and only then release the reservation.
- The named check `fail`, or another check red beside its `pass`: report `GATE: ci <headSha> failure` and treat it as a red local gate; the PR stays unmerged.
- Anything else (the named check absent, `skipped` (neutral included) or `cancelled`, the PR in conflict, checks unreadable or still `pending` at 30 minutes): run the local gate.

The merge still needs the verifier's PASS and green CI. The promote and release gates do not change.
