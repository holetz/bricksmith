---
allowed-tools: Bash(cq:*), Bash(cq.cmd:*), Bash, Read, Edit, Write, AskUserQuestion, Skill
---

# /quenching-git release — conduct one release: select, test, promote, publish, return

**Input**: `$ARGUMENTS` — optionally `spec:<id>` (the release to resume), `specs:<id>,<id>` (the
specs to carry), the exact `X.Y.Z` (omitted → proposed from what accumulated), `remote:<name>`
(default `origin`), `draft` (a GitHub Release created as a draft) and two declarations:
`autonomous` pre-answers the selection of the `specs:` given and step 5's confirmation; `merge`
authorizes the merge into the primary.

A release is one flow. The target's configuration turns each stage on, and `release_status` says
which are on, which are done and what comes next, so any session resumes one from there:

| Stage | On when | Step |
| --- | --- | --- |
| select | `shared.git.promotion: selective` | 2 |
| test | `specs.release.testCost` or `specs.release.run`, integration flow, a store with artifacts | 3 |
| promote | integration flow | 4 |
| publish | `specs.release.publish`, else a `CHANGELOG.md` | 5 |
| return | integration flow | 6 |

The target's own version artifacts (a `package.json`, a `pyproject.toml`) move by its standards;
this flow versions the changelog and the tag only.

**`Bash`, `Write` and `Edit`.** Steps 3 and 6 run the commands the target declares
(`specs.release.run`, `specs.release.window`), which no pattern can enumerate; step 3 writes the
executor of the tests; step 5 edits `CHANGELOG.md` when the human corrects the entry. No other step
uses them beyond the calls it shows.

## Workflow

**One file per step, read whole when the step runs and not before.** After each stage, repeat step
1's read and go to the step of its `next`; a stage that is off is skipped.

### 1. Read where the release stands
Run it from [step 1](.agents/skills/quenching-git/references/release-stages/step-1-resolve.md).
**Done when:** the conducting spec, or its absence, and `next` are known, or the run stopped on a refusal.

### 2. Select
Run it from [step 2](.agents/skills/quenching-git/references/release-stages/step-2-select.md).
**Done when:** one spec conducts the release and names every spec it carries.

### 3. Test
Run it from [step 3](.agents/skills/quenching-git/references/release-stages/step-3-test.md).
**Done when:** the consolidated tests passed and `test-cost.json` and `testCost` say so.

### 4. Promote
Run it from [step 4](.agents/skills/quenching-git/references/release-stages/step-4-promote.md).
**Done when:** the PR merged into the primary and its specs carry `released.date`, or the stop is reported.

### 5. Publish
Run it from [step 5](.agents/skills/quenching-git/references/release-stages/step-5-publish.md).
**Done when:** the tag is on the remote and the publish answered, or the run stopped at the step
that refused.

### 6. Return and report
Run it from [step 6](.agents/skills/quenching-git/references/release-stages/step-6-return.md).
**Done when:** `next` is null and the report names every stage, or what is pending.

## Invariants

- The merge into the primary needs its own declaration: the word `merge`, or the human's yes on step
  4's sheet. `autonomous` alone stops before it with the sheet.
- Never push to the integration branch; to the primary, only step 5's release commit and tag.
- Never tag before the confirmation, and never publish before the tag is on the remote.
- A cost verdict of `stop` or `unknown` is the human's to answer, `autonomous` included.
- The changelog entry is the one source of the notes: the tag message and the provider release read
  it, never a generated summary.
- Never rewrite a published tag or a release another run created: a correction is a new version.
