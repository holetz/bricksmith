# /quenching-git release — step 4, promote

Follow [promote.md](.agents/skills/quenching-git/references/promote.md) from its step 1 with what this
flow already holds; its back-merge is step 6 here.

- **`signal.undone` or `signal.undoneDoubtful` is there** → stop before anything else, stamping none,
  whatever `waiting` says: a revert on the primary took out, or may have taken out, what a promote
  delivered. Report the `remedy` of each row of `git_read(verb="inventory")`'s `undone` and
  `undoneDoubtful`. Merging the integration branch again brings nothing back: the revert itself is
  reverted through a PR into the primary. A sub-agent returns `STATE: blocked`, `NOTE: needs-human:`.
- **`signal.reverted` lists a member** → stop before anything else, stamping none. It has a revert in its
  history, and the human decides: promote it by hand, by the `remedy` of `git_read(verb="inventory")`, or
  take it out of the release spec's `## Tasks`. A sub-agent returns `STATE: blocked`, `NOTE: needs-human:`.
- **`signal.doubtful` lists a member** → it is in doubt (an equal patch, or a copy in part): report its `remedy` of
  `git_read(verb="inventory")` and stop, stamping none; a person picks the way out (a sub-agent returns
  `needs-human:`). The promote is not done while it is listed.
- **`promotion: merge`** → its steps 2 and 3, the whole integration branch.
- **`selective`** → its §Selective promotion with the members' ids. `signal.branch` names the branch
  step 3 built and pushed: go straight to the PR. `signal.missing` lists commits it lacks: a fix that
  arrived later (`resume=true`, and step 3's part f), or a copy that came out empty (`skipped`, reason
  `empty`). The empty one keeps its member in `waiting` until the primary has its trailer: before the PR,
  on that branch, `git commit --allow-empty` with `(cherry picked from commit <sha>)` in the body, and push.
- A release spec (a composite) goes as `spec=<release>` on `pr_create` and `pr_merge`, which stamp its
  `pr` and `merge`. A spec conducting its own release passes no `spec=`: those records are its own PR's.
- `waiting` empty with `unreleased` listed → the PR merged and only the stamps are missing: stamp
  `released.date` and go on.

**The merge asks for its own declaration.** The word `merge` in the input, or the yes on the sheet that
shows the PR, the specs and the test verdict, authorizes it. With `autonomous` alone, open the PR and
stop with that sheet; a sub-agent returns `STATE: blocked`, `NOTE: needs-human:` carrying it.
