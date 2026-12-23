---
allowed-tools: Bash(cq git base:*), Bash(cq git conventions:*), Bash(cq git state:*), Bash(cq git push:*), Bash(cq git pr create:*), Bash(cq git pr probe:*), Bash(cq git pr record:*), Bash(cq specs config:*), Bash(cq specs status:*), Bash(cq specs show:*), Bash(cq components read:*), Bash(gh repo view:*), Read, AskUserQuestion
---

# /quenching-git pr-create — push and open the pull request

**Input**: `$ARGUMENTS` — a spec id (derives title, body and the provider's issue/work-item
link), or free text to use as the PR title. Append `remote:<name>` to select a remote; omitted
→ `origin`. Omitted title → ask. The word `autonomous` is the human's pre-answer to step 4's
confirmation, given by a conductor launched with `--autonomous`: see step 4.

Opens the PR and **stops there** — merging is `/quenching-git merge`'s, on its own confirmation,
except in an `autonomous` orchestrated run, where the `spec-orchestrator` merges the PR
of a spec the next wave depends on.
The route follows `specs_read(verb="config")` through `cq git pr` verbs with a fixed argv: `github`
runs `gh` underneath, `azure-boards` runs `az repos` with no `--auto-complete` and no
`--bypass-policy`; an unknown or unauthenticated provider has no route here and stops.

## Workflow

### 1. Confirm the route exists, and resolve the base
```text
specs_read(verb="config")
components_read(verb="read", path=".agents/quenching/references/git/conventions.md", sections=["§The declared-directive layer"])
git_read(verb="conventions")   # `config.prTitle`, `config.prBody`
git_read(verb="state")   # `remotes`: every remote and its URL
git_read(verb="base")
git_read(verb="pr_probe")   # the provider's read-only probe: exit 0 route, exit 1 `reason`
```
Confirm the selected remote's host matches the configured provider; under an SSH alias the host names
none, and the `provider` of `specs_read(verb="config")` stands for it. A missing/mismatched origin,
`NO-ROUTE`, or a probe exiting 1 (`no-route`, `unauthenticated`) → say plainly there is no PR route
here and stop, with the key the probe's `message` names.
`git_read(verb="base")` supplies the base and `isDefault`: the integration branch when
`shared.git.integrationBranch` is declared (`flow: integration`), else the primary. With a spec id,
the spec's own `branch.base` record wins over it — write-once, so a spec cut before a flow change
still targets the branch it was cut from. Under `flow: integration` a PR into `releaseBranch` is this
flow's only when `branch.base` names it (a `hotfix/` branch, cut from the primary); from any other
branch it is `/quenching-git promote`'s, never this flow's. **Done when:** the provider route, the base
branch, and which layer governs `prTitle` and `prBody` are all resolved.

### 2. Resolve title, body and the provider link
A spec id in `$ARGUMENTS` → read its provider-owned status once, then read the named sections once:
```text
specs_read(verb="status", spec=<id>)
specs_read(verb="section", spec=<id>, headings="Problem,Proposal,Impact,Validation,Tasks")
```
The status payload supplies the spec `title`, `path`, `branch` facts and task counts. The section
payload supplies the text: the body is markdown built from each section's `body` field. A caller without the `specs_read(verb="section")` grant (the `spec-orchestrator`) reads
the same sections through `.agents/quenching/bin/cq specs show --spec "<id>" --full`, a verb with no write flag <!-- cli: flag -->.

§The declared-directive layer's table governs each of the two artifacts independently:
`config.prTitle` and `config.prBody` from step 1 where declared, else the target's docs, else the
default builder below. **The declared directive says how to shape the text**, over the same spec material; a section the
spec does not carry stays absent under any directive.

The default builder, and the fallback under a directive that shapes only one of the two: the spec
title; the non-empty `Problem`, `Proposal`, `Impact` and `Validation` sections under headings with
those names; a `Tasks` summary using the status counts (`checked`/`total`); and the resolved
branch facts when present, in that order.
Omit an absent or empty optional section — never replace it with invented prose.
Build the body whole on both providers. On Azure the API refuses a PR description longer than 4000
characters; past that limit `git_external(verb="pr_create")` cuts the description at the last
`\n## ` section boundary that fits, with the closing note "Corpo completo no primeiro comentário
deste PR.", and posts the whole body as the PR's first comment thread (markdown, closed). The payload
then carries `descriptionTruncated` and `bodyComment`. A failed comment does not undo the PR: the
verb still exits 0, and its `findings` carries `git-pr-azure-comment-failed`, which step 6 reports.

The status `item` is the one fact about the spec's tracker item: `{provider, number}`, or `null`,
decided by `cq` from the store and the `card` record. Read it; never derive an item from `path`
(`quenching:specs/778.md` carries the spec id, not the card's number) or from the spec id. The PR's
own provider is the one step 1 confirmed. `item.provider` `github` and a PR on `github` → append
exactly `Closes #<n>` to the generated body, `<n>` being `item.number`. `item.provider`
`azure-boards` and a PR on `azure-boards` → pass `work_item=<n>` (`item.number`) to
`git_external(verb="pr_create")`; do not invent a `Closes #<n>` sentence. `item` null, or a provider
that differs from the PR's: end the body with `Spec <id>`, with no closing keyword and no `#<id>`
(GitHub would link an unrelated issue). In doubt it is `Spec <id>`: a missing `Closes` is
recoverable, closing someone else's issue is not.
Free text → that text is the title; ask for a body and, when applicable, whether an issue/work item
should be linked. **Done when:** the title, body, provider-native link (or its absence), and base
are fixed.

### 3. State the link's real effect before pushing
For `github` with an issue, **measured**: `Closes #<n>` populates `closingIssuesReferences` only when the PR's
base **is** the repository's own default branch; otherwise it cross-references the issue but does
not close it on merge. State that case from `isDefault`. For `azure-boards`, state that the native
`--work-item <n>` association will be attached to the PR; `--transition-work-items`, when
chosen, asks Azure to transition linked work items when the PR is completed; and
`--delete-source-branch`, when the separate deletion offer is accepted, asks Azure to delete
the source branch after the PR is completed and merged. Preserving the source branch is the default.
**Done when:** the provider-native link and branch-deletion effects are stated before publication.

### 4. Push and open, on one confirmation
**With `autonomous` in the input**, the confirmation is already given: state the remote (`origin`
unless `remote:<name>` was passed), the branch and the title (shaped by `config.prTitle` where declared, else the spec's title, verbatim), skip the
question, and run the commands below. The token covers exactly those three: an absent title or a missing spec id is still
asked, and `--delete-source-branch` is not added. Without the token, the confirmation below stands.

Show the remote, the branch name it pushes under, and the title/body, and put them on a
decision sheet ([specs-develop/questions.md](.agents/quenching/references/specs-develop/questions.md) §1; A confirm, B decline) that ends the turn — and a sub-agent holds no `AskUserQuestion`, so without `autonomous` it returns `STATE: blocked`, `NOTE: needs-human:` carrying the sheet (§1):
For Azure, show the work item id, whether the separate source-branch deletion offer was accepted
(`delete_source_branch`), and whether `transition_work_items` is included in the
command the human is confirming. The deletion offer defaults to preserve the branch.
```text
git_external(verb="push", branch=<branch>, remote=<remote>)
git_external(verb="pr_create", base=<base>, head=<branch>, title="<title>", body="<body>", spec=<id>)   # spec= only with an ID
# azure-boards only, added to the same call:
#   work_item=<n>, transition_work_items=true, delete_source_branch=true
```
The verb selects the host from the configured provider and refuses the Azure-only flags on GitHub.
Its payload carries `number`, `url` (the `webUrl`) and, on Azure, `apiUrl`: show `webUrl` as **Link para revisão** and
`apiUrl` as **API URL**. For Azure, `webUrl` is
`repository.webUrl/pullrequest/pullRequestId`, while the response's `url` remains `apiUrl`; never
show a URL containing `/_apis/` as the Link para revisão. Both ends are explicit: `base`,
and `head=<branch>` (the branch resolved in step 1, never the one the cwd holds); `git_external(verb="push", branch=<branch>)` names its branch the same way. `git_external(verb="push")` publishes
`refs/heads/<branch>` under its own name with upstream and never forces it (only the spec store branch, synced after it, is rewritten under `--force-with-lease`); `git_external(verb="pr_create")`
returns the PR's `number` and `url`, and with `spec=<id>` stamps the spec's `pr` record with them
(step 5), reporting it as `pr` in its payload; exit 1 with `reason: stamp-failed` means the PR exists and the record does not. Read
the created PR's `id`, `webUrl` and `apiUrl` from the normalized JSON/CLI result.
Where the specs or their cards live on Azure Boards, both verbs first read those Boards through
`az` (one GET on the resolved project), because git authenticates apart from `az` and a push that
lands before a 401 leaves a branch with no record and no PR. Exit 2 `sp-az-unauthenticated` means
nothing was published: stop and tell the person to run `az login --allow-no-subscriptions` in
their own terminal (a sub-agent returns `STATE: blocked`, `NOTE: needs-human:` with that line),
then retry the same call. A payload with `boards`
(`sp-az-destination-conflict`) means the code was published and no card was touched: show its message
and let the person choose which `specs.store.azure` to declare.
**Done when:** the provider-specific publication succeeded or its failure is reported verbatim.

The PR's number and URL are a git fact no derivation reproduces, which is why step 5 stamps them. A
target that carries `standards/workflows/plan-git-record.md` states it there, under §Three
frontmatter records.

### 5. Stamp, with an ID
On both providers the verb of step 4 already stamped it: pass `spec=<id>` there and skip this
step. The verb checks `spec` (it exists, and owns `head`) before the PR is created, so a wrong id
opens nothing, and it writes the record through `specs_write(verb="record")`'s function, so the `spec-orchestrator`, which holds no spec write, stamps it too; exit 1 with `reason: stamp-failed` means the PR
exists and the record does not, and exit 1 with `reason: store-not-synced` means the PR exists and the record is stamped only in this clone, because the store sync after it failed (`specs_external(verb="push")` sends it). Either way the payload keeps `url` and `number`: adopt that PR, never open a second. A PR opened outside the verb is stamped with
`git_external(verb="pr_record", spec=<id>, head="<branch>", number=<provider-pr-id>, url=<webUrl>)`.
`pr:` is **write-many** — a later PR on the same spec is a new fact.
No ID → nothing to stamp; report the PR number and URL only. **Done when:** the record is stamped
(with an ID) or the report carries the PR's own facts (without one).

### 6. Report
State the provider, PR id, **Link para revisão** (`webUrl`), **API URL** (`apiUrl`), base it targets, the effect of the native issue/work-item
link (step 3), and **which layer governed the title and the body**. **Done when:** all five facts
are named.

## Invariants

- Route GitHub through `gh` and Azure through `az`, only via `git_external(verb="pr_create")`, always with `base`.
- Publish to the selected remote (`origin` when omitted).
- Offer `--delete-source-branch` as a separate choice that removes the source branch after
  completion; include it only on the human's confirmation of that exact deletion.
- Push and open the PR on the human's confirmation of the exact remote, branch and title shown; the
  `autonomous` word is that confirmation, for those three only.
- Report a provider-native link's effect as the host CLI documents it, with the provider and the base.
- Read declared conventions; never install `docs/standards/git/**` into the target or write
  `gitConventions` into its `.agents/quenching.json`.
