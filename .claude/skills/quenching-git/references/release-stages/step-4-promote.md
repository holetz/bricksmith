# /quenching-git release — step 4, promote

Follow [promote.md](.agents/skills/quenching-git/references/promote.md) from its step 1 with what this
flow already holds; its back-merge is step 6 here.

- **`promotion: merge`** → its steps 2 and 3, the whole integration branch.
- **`selective`** → its §Selective promotion with the members' ids. `signal.branch` names the branch
  step 3 built and pushed: go straight to the PR. `signal.missing` lists commits it lacks: a fix that
  arrived later (`resume=true`, and step 3's part f), or a copy that came out empty.
- A release spec (a composite) goes as `spec=<release>` on `pr_create` and `pr_merge`, which stamp its
  `pr` and `merge`. A spec conducting its own release passes no `spec=`: those records are its own PR's.
- `waiting` empty with `unreleased` listed → the PR merged and only the stamps are missing: stamp
  `released.date` and go on.

**The merge asks for its own declaration.** The word `merge` in the input, or the yes on the sheet that
shows the PR, the specs and the test verdict, authorizes it. With `autonomous` alone, open the PR and
stop with that sheet; a sub-agent returns `STATE: blocked`, `NOTE: needs-human:` carrying it.
