---
allowed-tools: Bash(cq:*), Bash(cq.cmd:*), Bash(git fetch:*), Bash(git log:*), Bash(git diff:*), Bash(git merge-base:*), Bash(git rev-parse:*), Read, AskUserQuestion
---

# /quenching-git promote — carry the integration branch to the primary, by PR

**Input**: `$ARGUMENTS` — optionally `remote:<name>` (default `origin`); the word `autonomous` is
the human's pre-answer to step 3's confirmation, given by a caller such as `/release`.

Under the integration flow (`shared.git.integrationBranch` declared) every spec merges into the
integration branch; only this flow reaches the primary (`releaseBranch`). It opens ONE PR
integration → primary, merges it under `shared.ci.enforce` — the full CI, never
`integrationEnforce` — and, when the primary carries content the integration branch lacks, opens
the back-merge PR primary → integration. It never pushes straight to either long-lived branch and
never versions or tags: a release is `/release`'s, which calls this flow first.

## Workflow

### 1. Resolve the flow, and refuse the trunk
```text
git_read(verb="base")   # `base`, `releaseBranch`, `flow`
git_read(verb="pr_probe")
```
`flow: trunk` → **stop**: base and primary are one branch and there is nothing to promote. Exit 2
(`git-flow-collision`, `git-flow-branch-missing`) → report it with its `remedy` and stop. No PR route
→ say so and stop. **Done when:** the integration branch, the primary and the PR route are
resolved, or the run stopped on one of them.

### 2. List what the promote carries, and build the PR
```bash
git fetch <remote> <base> <releaseBranch>
git log --merges --format='%H%x09%s' <remote>/<releaseBranch>..<remote>/<base>
```
Nothing ahead (`git rev-list --count <remote>/<releaseBranch>..<remote>/<base>` is 0) → report
"nothing to promote" and go to step 4. Otherwise the title is `Promote <base> → <releaseBranch>
(<YYYY-MM-DD>)` and the body lists each integrated spec — the merge subjects, with the spec id
and its `merge` record (`specs_read(verb="status", spec=<id>)`) where a subject names one — then a
count of the commits carried. Nothing beyond what the log and the records say. **Done when:** the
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
No `spec=`: the promote stamps no spec record — a spec is `done` when it enters the integration
branch. `pr_merge` reads the PR's base from the provider, so `shared.ci.enforce` and a `full` gate
record apply; a red, pending or unproven check is reported verbatim with the PR left open, never
retried with a weaker value. **Done when:** the promote PR merged, or its refusal is reported with
the PR's URL.

### 4. Back-merge, when the primary carries what the integration branch lacks
```bash
git fetch <remote> <base> <releaseBranch>
git merge-base --is-ancestor <remote>/<releaseBranch> <remote>/<base>
```
Exit 0 → the integration branch already holds the primary; nothing to do. Otherwise (a release bump,
a hotfix, the promote's own merge commit) open the back-merge under the same confirmation:
```text
git_external(verb="pr_create", base=<base>, head=<releaseBranch>, title="Back-merge <releaseBranch> → <base> (<YYYY-MM-DD>)", body="<the commits the primary carries>")
git_external(verb="pr_merge", url=<url>, wait=<seconds>)
```
It merges under `integrationEnforce`, because its base is the integration branch. **Done when:**
`git merge-base --is-ancestor <remote>/<releaseBranch> <remote>/<base>` exits 0 after a fresh fetch,
or the back-merge PR's refusal is reported with its URL.

### 5. Report
The two PRs (URL, merged or open and why), the specs promoted, and the ancestry check's result.
**Done when:** every fact steps 2–4 produced is named.

## Invariants

- Never run under the trunk flow, and never push to the integration branch or the primary: both
  move only by a merged PR.
- The promote PR follows `shared.ci.enforce` and a `full` gate record; `integrationEnforce` never
  applies to it.
- Never version, tag or stamp a spec record here.
- Never `--delete-source-branch`: both branches are long-lived.
