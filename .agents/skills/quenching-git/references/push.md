---
allowed-tools: Bash(cq:*), Bash(cq.cmd:*), Bash(git status:*), Bash(git branch --show-current:*), Bash(git remote:*), Bash(git rev-parse:*), Bash(git rev-list:*), Bash(git log:*), Bash(git reflog:*), Bash(git ls-remote:*), Bash(python3:*), Read, AskUserQuestion
---

# /quenching-git push — publish one branch, without opening a PR

**Input**: `$ARGUMENTS` — omitted means the current branch on `origin`; one positional argument
names a branch; `--remote <remote> [branch]` names the remote and optionally the branch. This command publishes only; it does not open or update a
pull request.

## Workflow

### 1. Resolve the destination and local preconditions

Read the current branch, working-tree status, remotes, remote URL and the base from:

```text
git_read(verb="base")
git_read(verb="state")   # `remotes`: every remote and its URL, without the credential it may embed
```

```bash
git status --porcelain --untracked-files=all
git branch --show-current
```

Refuse a dirty tree, detached HEAD, missing remote, missing branch, or a target equal to either
long-lived branch the payload names: the resolved `base` or its `releaseBranch` (one branch under
the trunk flow, two under the integration flow). Both receive work only through a PR. The default remote is `origin`; an alternate remote requires `--remote`. **Done when:** the
remote URL, local branch, target ref and base comparison are known, or the refusal names its cause.

### 2. Measure upstream, divergence and commits to publish

Resolve the local branch and its upstream with `git rev-parse`; inspect the remote ref with
`git ls-remote`; when it exists, measure ahead/behind with `git rev-list --left-right --count` and
list the commits to publish with `git log`. A branch behind or divergent from its remote is a
refusal for `/quenching-git sync` **unless** `git reflog show <branch>` proves the remote tip was
the branch's prior tip and the local commits are the same work after a rebase. That one proven
case is a lease publication, not a normal push; an unproven divergence remains a refusal. An
absent remote branch is a new upstream candidate. No commits ahead is an informational no-op.
**Done when:** the exact refspec, upstream action, lease expectation and commit list are known, or
publication is refused without a push.

### 3. Prepare the normal push command

Publish the selected branch, never `HEAD`: the push normal is
`git_external(verb="push", branch=<branch>, remote=<remote>)`, which checks the local branch, spells
`refs/heads/<branch>:refs/heads/<branch>`, sets the upstream and syncs the spec store. For the one
rebase proven in step 2, prepare
`git_external(verb="push", branch=<branch>, remote=<remote>, lease=<expected-remote-sha>)`, run from
the checkout that has `<branch>` checked out: the full sha the remote must still hold. An unproven refusal stands; the refspec, hooks and the index are left alone. **Done when:** one normal or lease push command is fixed, or
the no-op/refusal is reported.

### 4. Show the write and ask once

Show the remote URL, local branch, destination branch, upstream action, ahead/behind counts and
every commit that will be sent. For a lease push, also show the expected remote SHA, the current
remote SHA and the commits being replaced. **The spec store.** Read the clone's pending store
writes with `specs_read(verb="status", spec=<any spec id>)` (its `pending` is the whole clone's:
`specs`, `artifacts`, `since`; take the id from `specs_read(verb="list", limit=1)`), never inferred.
A normal push with `pending` non-null shows them and the destination, always `origin` (the store
goes there whatever `--remote` says), beside the branch's remote; `pending` null shows nothing. A
lease push does not send the store, and the sheet says so when `pending` is non-null. Put a decision sheet ([specs-develop/questions.md](.agents/quenching/references/specs-develop/questions.md) §1; A confirm, B decline) for confirmation of exactly
that normal or lease push, and end the turn. A changed destination, branch, remote URL, lease or commit list requires
a fresh run and a new confirmation. **Done when:** the human confirms or declines the exact
publication.

### 5. Publish and report

Run only the confirmed push, normal or lease, through the verb. Preserve Git's failure and output
verbatim. After a lease push the spec store is **not** sent:
report that its pending writes stay local and name `specs_external(verb="push")` as a separate step,
without running it. On success, report the new upstream and pushed commits, then name
`/quenching-git pr-create` as a possible later action without invoking it. **Done when:** the push
succeeded with its remote facts, or its refusal/failure is reported and no bypass was attempted.

## Invariants

- Publish the selected local branch to the selected remote, plus the spec store to `origin` when the
  normal push's confirmation showed it; nothing else.
- Refuse dirty trees, detached HEAD, the base and the `releaseBranch`, missing remotes, unproven behind/divergent
  upstreams and bare force requests before any push.
- `--force-with-lease` is for the proven local-rebase case, after showing the expected remote SHA and
  receiving a fresh confirmation.
- Success is the push command's own result.
