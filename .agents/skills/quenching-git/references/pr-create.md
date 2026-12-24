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

Each long step is a file of its own: load it whole when the step begins, with the client's file
reader (`Read`). Its `Done when:` stays here.

### 1. Confirm the route exists, and resolve the base
Run it from [step 1](.agents/skills/quenching-git/references/pr-create-stages/step-1-confirm-the-route-exists.md), read whole.

**Done when:** the provider route, the base
branch, and which layer governs `prTitle` and `prBody` are all resolved.

### 2. Resolve title, body and the provider link
Run it from [step 2](.agents/skills/quenching-git/references/pr-create-stages/step-2-resolve-title.md), read whole.

**Done when:** the title, body, provider-native link (or its absence), and base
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
Run it from [step 4](.agents/skills/quenching-git/references/pr-create-stages/step-4-push-and-open.md), read whole.

**Done when:** the provider-specific publication succeeded or its failure is reported verbatim.

### 5. Stamp, with an ID
Run it from [step 5](.agents/skills/quenching-git/references/pr-create-stages/step-5-stamp.md), read whole.

**Done when:** the record is stamped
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
