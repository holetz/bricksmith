# /quenching-git release — step 5, publish

Runs from a checkout standing on `releaseBranch`, clean and up to date with
`<remote>/<releaseBranch>` (`git_read(verb="state")`); none → stop and name it.

**a. Draft the entry.**
```text
git_write(verb="release_draft", release_version="<X.Y.Z>")
```
Without a version in the input, propose one from the payload's `merges` and `## Unreleased` body: a
breaking change to a consumer's contract → major, a new capability → minor, a fix or prose → patch.
`merges` empty and no `## Unreleased` body → nothing to release: report it and stop. `exists: true` →
the entry is already written and is used as it stands.

**b. One plan, one confirmation.** Show the version, the entry's body as it will be written, and the
plan: "write `## X.Y.Z` into `CHANGELOG.md`", "commit it alone and create the annotated tag on
`<releaseBranch>`", "push the branch and the tag to `<remote>`", "publish the provider's release" and,
under the integration flow, "back-merge `<releaseBranch>` → `<base>` by PR". One decision sheet
([specs-develop/questions.md](.agents/quenching/references/specs-develop/questions.md) §1; A confirm,
B decline, the correction of the body free text in the reply); `autonomous` is that confirmation,
pre-given. A sub-agent without it returns `STATE: blocked`, `NOTE: needs-human:` carrying the sheet.
Declined → nothing is written.

**c. Write, tag, push and publish.**
```text
git_write(verb="release_draft", release_version="<X.Y.Z>", write=true)   # a corrected body: `Edit` CHANGELOG.md instead
git_write(verb="release_tag", release_version="<X.Y.Z>")
```
```bash
QUENCHING_RELEASE=1 git push <remote> <releaseBranch> <X.Y.Z>
```
```text
git_external(verb="release_publish", release_version="<X.Y.Z>", remote="<remote>")   # draft=true on request
```
`release_tag` refuses (exit 2) a checkout off the primary, a tree dirty beyond `CHANGELOG.md`, an
absent entry or an existing tag, and writes nothing; its `partial: true` names a release commit left
untagged — report it and stop. A refused push stops before the publish. `release_publish` exit 2
`git-release-no-provider` → the tag is the release; say so. Exit 1 (`gh` refused) → the tag stands on
the remote: report **provider release pending** with `gh`'s message; a re-run of `release_publish`
is idempotent (`action: edit`).

**d. Stamp the version** on each member, or with no conducting spec on each spec id the draft's
`merges` named, whose `released` record has a date and no version, keeping its date:
```text
specs_write(verb="record", spec=<id>, name="released", fields={"date": "<its date>", "version": "<X.Y.Z>"})
```
