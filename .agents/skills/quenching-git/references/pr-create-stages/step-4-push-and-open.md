# /quenching-git pr-create — step 4, push and open, on one confirmation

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
`pr_create` never pushes: it reads the head on the remote (`origin`, else the only one) first.
Exit 2 `git-pr-head-not-on-remote` carries the call that solves it in `remedy`: run it, then repeat
`pr_create`. A payload with `warnings` (the remote could not be read, or its head is behind the
local branch) is reported as it came. GitHub's "Head sha can't be blank" refusal of a head the remote
holds is retried once by the verb itself; `adopted: true` means an open PR of that head was taken.

Where the specs or their cards live on Azure Boards, both verbs first read those Boards through
`az` (one GET on the resolved project), because git authenticates apart from `az` and a push that
lands before a 401 leaves a branch with no record and no PR. Exit 2 `sp-az-unauthenticated` means
nothing was published: stop and tell the person to run `az login --allow-no-subscriptions` in
their own terminal (a sub-agent returns `STATE: blocked`, `NOTE: needs-human:` with that line),
then retry the same call. A payload with `boards`
(`sp-az-destination-conflict`) means the code was published and no card was touched: show its message
and let the person choose which `specs.store.azure` to declare.

The PR's number and URL are a git fact no derivation reproduces, which is why step 5 stamps them. A
target that carries `standards/workflows/plan-git-record.md` states it there, under §Three
frontmatter records.
