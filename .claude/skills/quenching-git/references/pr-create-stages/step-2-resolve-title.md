# /quenching-git pr-create — step 2, resolve title, body and the provider link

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
should be linked.
