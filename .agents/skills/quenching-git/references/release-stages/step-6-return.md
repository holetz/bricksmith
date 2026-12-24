# /quenching-git release — step 6, return and report

**a. Back-merge**, the consequence of the merge or the release already authorized:
```text
git_external(verb="back_merge", remote="<remote>", wait=<seconds>)
```
Exit 1 → report **back-merge pending** with the PR's `url`, the `reason` and, on
`back-merge-conflict`, the `files` and the `recipe`. The release stands, the window stays open, and
the run stops here: calling it again resumes.

**b. Close the window**, when `signal.window` is this release's:
```text
git_read(verb="window_show")                   # commands.close
git_external(verb="window_close", spec=<id>)
```
Announce `commands.close` as returned and run it yourself. With the window already closed, a
`close` carrying `{id}` comes under `templates`: it is not ready, so do not run it; ask the human
whether the close still has to run, and with which command.

**c. Close the release spec**, when a composite conducted it: its `## Outcome` says what went, the
tests' verdict, estimated and actual cost, the version and what stayed; then
`specs_write(verb="promote", spec=<release>, to="archive", outcome="done")`.

**d. Report**, from a last `release_status` read: the specs carried, the tests and their cost, the
promotion PR, the version with the release's `kind` (`release` or `tag`) and `url`, the back-merge's
PR, and anything pending.
