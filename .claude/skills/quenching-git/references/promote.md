---
allowed-tools: Bash(cq:*), Bash(cq.cmd:*), Bash(git fetch:*), Bash(git log:*), Bash(git diff:*), Bash(git merge-base:*), Bash(git rev-parse:*), Read, AskUserQuestion
---

# /quenching-git promote — carry the integration branch to the primary, by PR

**Input**: `$ARGUMENTS` — optionally `remote:<name>` (default `origin`); under
`shared.git.promotion: selective`, the spec ids to promote (`specs:<id>,<id>`), chosen by the caller;
the word `autonomous` is the human's pre-answer to step 3's confirmation, given by a caller such as
`/release`.

Under the integration flow (`shared.git.integrationBranch` declared) every spec merges into the
integration branch; only this flow reaches the primary (`releaseBranch`). It opens ONE PR
integration → primary, merges it under `shared.ci.enforce` — the full CI, never
`integrationEnforce` — and, when the primary carries content the integration branch lacks, opens
the back-merge PR primary → integration. Under `shared.git.promotion: selective` it carries only
the chosen specs instead, copied onto a promotion branch cut from the primary (§Selective
promotion). This is the promote stage of `/quenching-git release`, which conducts the whole release and
reads this file for it; run alone, it promotes and versions or tags nothing.

## Workflow

### 1. Resolve the flow, and refuse the trunk
```text
git_read(verb="base")   # `base`, `releaseBranch`, `flow`, `promotion`
git_read(verb="pr_probe")
```
`flow: trunk` → **stop**: base and primary are one branch and there is nothing to promote. Exit 2
(`git-flow-collision`, `git-flow-branch-missing`, `git-promotion-needs-integration`) → report it
with its `remedy` and stop. `promotion: selective` → steps 2 and 3 run as §Selective promotion
below; step 4 is the same. No PR route
→ say so and stop. **Done when:** the integration branch, the primary and the PR route are
resolved, or the run stopped on one of them.

### 2. List what the promote carries, and build the PR
```bash
git fetch <remote> <base> <releaseBranch>
git log --merges --format='%H%x09%s' <remote>/<releaseBranch>..<remote>/<base>
```
`git_read(verb="inventory")` lists `undone` or `undoneDoubtful` → a revert on the primary took out, or
may have, what an earlier promote delivered: report each `remedy` and **stop**, stamping nothing.
Merging again brings nothing back, so the person reverts that revert through a PR into the primary; a
sub-agent returns `needs-human:`.
Nothing ahead (`git rev-list --count <remote>/<releaseBranch>..<remote>/<base>` is 0) → report
"nothing to promote" and go to step 4. Otherwise the title is `Promote <base> → <releaseBranch>
(<YYYY-MM-DD>)` and the body lists each integrated spec — the merge subjects, with the spec id
and its `merge` record (`specs_read(verb="status", spec=<id>)`) where a subject names one — then a
count of the commits carried. **Done when:** the
title and body are fixed, or there is nothing to promote.

### 3. Open and merge, on one confirmation
Show the remote, `head=<base>`, `base=<releaseBranch>`, the title and the spec list on a decision
sheet ([specs-develop/questions.md](.agents/quenching/references/specs-develop/questions.md) §1;
A confirm, B decline) that ends the turn; `autonomous` in the input is that confirmation, pre-given.
A sub-agent without it returns `STATE: blocked`, `NOTE: needs-human:` carrying the sheet.
```text
git_external(verb="pr_create", base=<releaseBranch>, head=<base>, title="<title>", body="<body>")
git_external(verb="pr_merge", url=<url>, wait=<seconds>)
```
No `spec=` on the PR: a spec is `done` when it enters the integration branch. `pr_merge` reads the
PR's base from the provider, so `shared.ci.enforce` and a `full` gate record apply; a red, pending
or unproven check is reported verbatim with the PR left open. `queued`, `unknown` and `pending`
with `message` `completion queued…` (not a pending check) are waits: run `pr_merge` again, up to 30
minutes in all, then report to the person.

**Once the promote PR merged, stamp the day the carried specs reached production** — each spec id
the PR body lists, with the merge day (UTC):
```text
specs_write(verb="record", spec=<id>, name="released", fields={"date": "<YYYY-MM-DD>"})
```
`specs_read(verb="flow")` reads it as the lead time to production and as the wait of the specs still
awaiting the promote. The stamp is idempotent: a spec that already carries `released` is left as
it is, and a stamp that failed is retried once and reported. A merge that carried no spec id stamps nothing. **Done when:** the promote PR merged and its listed specs
carry `released`, or its refusal is reported with the PR's URL.

### Selective promotion — steps 2 and 3 under `promotion: selective`
No spec ids in the input → **stop** and ask for them: the choice (with the dependencies) is the
caller's, and this flow never infers it. Read what the integration branch carries:
```bash
git fetch <remote> <base> <releaseBranch>
```
```text
git_read(verb="inventory")   # specs[{spec, merge, entered, ageDays, commits, paths, probableDependencies, doubts}], doubtful, unowned, unownedDoubtful, reverted[{spec, reverts, commits, remedy}], undone, undoneDoubtful
```
An id the inventory does not list in `specs` → stop and name it. One in `doubtful`, and every row of
`unownedDoubtful`, is in doubt (an equal patch, or a copy in part): report its `doubts` and `remedy`; a person picks
the way out, never this flow (`git-promotion-doubtful-spec` says the same; a sub-agent returns
`needs-human:`). One in `reverted` has a revert in its
history: report its `reverts` (sha, `on` which branch, what it `undoes`) and its `remedy`, the promotion by hand. A chosen spec whose `probableDependencies`
names a spec left out, or whose `dependsOn` (`specs_read(verb="status", spec=<id>)`) names one still
listed, goes on the sheet as a warning; never add it yourself. `unowned` commits are listed and
never promoted. Compose the branch name with `gitConventions.branchName` (`git_read(verb="conventions")`), else `promote/<YYYY-MM-DD>`, then build it in a clean checkout:
```text
git_write(verb="promotion_branch", specs=["<id>", "<id>"], name="<branch>")
```
Exit 2 `git-promotion-conflict` → a source file conflicts: show the files and the original diff,
and the policy — **the primary prevails** (a hotfix already there is kept); the human resolves and
stages it, then the same call with `resume=true`. Exit 2 `git-promotion-hook-refused` or
`git-promotion-regenerate-failed` → report the output verbatim; after the fix, `resume=true`. Any
other exit 2 is reported with its `remedy` and stops.

The title is `Promote <ids> → <releaseBranch> (<YYYY-MM-DD>)` and the body lists spec by spec the
commits copied (the payload's `applied`, source → copy). Then, on step 3's confirmation:
```text
git_external(verb="push", branch=<branch>)
git_external(verb="pr_create", base=<releaseBranch>, head=<branch>, title="<title>", body="<body>")
git_external(verb="pr_merge", url=<url>, wait=<seconds>)
```
The PR follows `shared.ci.enforce` and a `full` gate record, as the whole-branch promote does. Once
it merged, stamp `released` **only on the ids passed to the verb** — never on every merge of the
range, which keeps the specs left behind. The integration branch stays ahead of the primary by
design: the inventory, not the commit count, says what is still to promote. **Done when:** the
promotion PR merged and the promoted specs carry `released`, or the stop is reported with what
resumes it.

### 4. Back-merge, when the primary carries what the integration branch lacks
Under the same confirmation, one call:
```text
git_external(verb="back_merge", remote=<remote>, wait=<seconds>)
```
It fetches, answers `action: none` when the integration branch already holds the primary, and
otherwise (a release bump, a hotfix, the promote's own merge commit) opens the PR, merges it under
`integrationEnforce`, because its base is the integration branch, and proves the ancestry after a
fresh fetch. Exit 1 leaves the PR open with its `url` and `reason`; `back-merge-conflict` adds the
`files` and the `recipe` (a branch cut from the primary, the integration merged into it, a PR into the
integration), which the human follows. **Done when:** the payload's `action` is `none` or `merged`
with exit 0, or the pending back-merge is reported with its URL and reason.

### 5. Report
The two PRs (URL, merged or open and why), the specs promoted, and the back-merge payload's `action`.
**Done when:** every fact steps 2–4 produced is named.

## Invariants

- Never run under the trunk flow, and never push to the integration branch or the primary: both
  move only by a merged PR.
- Under `selective`, promote only the ids the caller chose: never a probable dependency on your
  own, never an `unowned` commit.
- The promote PR follows `shared.ci.enforce` and a `full` gate record; `integrationEnforce` never
  applies to it.
- Never version, tag or stamp a spec record here.
- Never `--delete-source-branch`: both branches are long-lived.
