# /quenching-git release — step 5, publish

Runs from a clean checkout on `releaseBranch`, not BEHIND `<remote>` (`git_read(verb="state")`); none → stop and name it.

**A release under way comes first**, whatever `next` says; `<X.Y.Z>` is the signal's:
- `signal.unpushed` → `signal.push` there: part c's `release_push`, then **the person pushes**.
  `signal.blocked` → report it.
- `signal.pending` with `newCommits` 0, or `unstamped` members with `commitsAfter` 0 → part c's
  `release_publish` of `signal.pending` (else `signal.tag`), then d.
- `signal.pending` with `newCommits` → name it (`unknown`: its `reason`), ask whether to publish
  it, and go on to the new version either way.

**a. Draft.** First name `signal.newerTags` (maybe abandoned) and ask once; `autonomous`
reports it.
```text
git_write(verb="release_draft", release_version="<X.Y.Z>")
```
No version given → propose from `merges` and `## Unreleased`: breaking for a
consumer → major, new capability → minor, else patch.
Both empty → nothing to release: stop. `exists: true` →
use it.

**b. One confirmation.** Show the version, the entry and the plan: "write `## X.Y.Z` into `CHANGELOG.md`", "commit it alone and create the annotated tag on
`<releaseBranch>`", "push the branch and the tag to `<remote>`", "publish the provider's release" and,
under the integration flow, "back-merge `<releaseBranch>` → `<base>` by PR". One sheet
([specs-develop/questions.md](.agents/quenching/references/specs-develop/questions.md) §1; A confirm,
B decline, fixes in the reply); `autonomous` pre-gives it. A sub-agent without it returns `needs-human:` with the sheet.
Declined → write nothing.

**c. Write, tag, push and publish.**
```text
git_write(verb="release_draft", release_version="<X.Y.Z>", write=true)   # corrected body: `Edit` it instead
git_write(verb="release_tag", release_version="<X.Y.Z>")
git_external(verb="release_push", release_version="<X.Y.Z>", remote="<remote>")
git_external(verb="release_publish", release_version="<X.Y.Z>", remote="<remote>")   # draft=true if asked
```
**The person pushes** on `git-release-unconfirmed`: give them `remedy` and wait (a sub-agent
returns `needs-human:`). Then read `release_status` again: publish only once `signal.unpushed` is gone
and `signal.tag` is `<X.Y.Z>`, both read from the remote; step 6 follows.

`release_tag` exit 2 `git-release-fragment-missing` → add the lines of its `paths` to the entry and
run it again; `allow_missing_fragments=true` only when the entry already says them.
`release_push` refuses (exit 2) all but a clean, tagged, lockstep, fast-forward primary. `release_tag` refuses (exit 2), writing nothing; `partial: true` (commit left untagged) → report it and stop, as on a refused push. `release_publish` exit 2
`git-release-no-provider` → tag only. Exit 1 (`gh` refused) → the tag stands: report **provider release pending** with `gh`'s message and stop before part d, whose stamp
says it is done; a re-run is idempotent (`action: edit`).

**d. Stamp the version**, same date, where `released` has a date and no version: each member,
or without a conducting spec each spec id in the draft's `merges`:
```text
specs_write(verb="record", spec=<id>, name="released", fields={"date": "<its date>", "version": "<X.Y.Z>"})
```
