# /quenching-git release — step 3, test

`<id>` is the conducting spec, `<ids>` its members. `signal` says what an earlier run left: resume
at the first part that is missing.

**a. The branch under test.** Under `selective`, build it as
[promote.md](.agents/skills/quenching-git/references/promote.md) §Selective promotion does, up to the
`promotion_branch` call and its refusals, named by `gitConventions.branchName` with `<id>` and the
handle `release-<YYYY-MM-DD>`. Under `merge` the integration branch itself is tested: there is no
branch to build, and nothing is ever pushed to it.

**b. Consolidate.** Read each member's test index (`settings.testIndex`) and the tests it lists. Merge
those that prove the same thing, and write, with `Write`, the executor and the list of consolidated tests, one path
per line, under `settings.executorRoot` with `<id>` in place of `{id}`; undeclared → ask where. Write
the table and prove that no original was lost:
```text
specs_write(verb="artifact_write", spec=<id>, name="test-cost.json", from_path=<file in the work area>)
specs_external(verb="test_cost", spec=<id>, check=true, specs=["<ids>"])
```
The table's shape is `/docs/standards/workflows/release-flow.md` §The record and the artifact; each
row's `covers` names the originals. `uncovered` (exit 1) → fix the consolidation, never the index.

**c. The cost gate**, only with `testCost` declared:
```text
specs_external(verb="test_cost", spec=<id>, estimate=true, tests=<the list>)
```
`pass` → go on, `by=session`. `stop` or `unknown` → one decision sheet with the rows by cost, the
total and the threshold: A the cuts that fit the threshold, each naming what it leaves unproven;
B run it all at that cost; C stop. With `total: null` the sheet shows the rows that came,
`partialTotal` labelled a partial subtotal and every test of `missing`: it is never the total, never
compared with the threshold and never stamped as `estimated` (leave `estimated` out). A cut is `"cut": true` in the table, and the estimate runs again
over the rest. Stamp the answer:
```text
specs_write(verb="record", spec=<id>, name="testCost", fields={"currency": …, "threshold": …, "estimated": <total>, "cuts": <n>, "verdict": …, "by": "<session|human-in-context>", "date": "<today>"})
```

**d. Bring the executor in, hold the environment, then run.** The executor is one commit of its own
(`git_write(verb="commit", subject="<branch>: executor of the release tests")`):
- `selective` → the last commit of part a's branch, then `git_external(verb="push", branch=<part a's branch>)`.
- `merge` → a commit on a work branch cut from `<base>`, `<id>` and `release-<YYYY-MM-DD>` in its name, that
  enters by PR, merged before the window opens:
  `git_external(verb="push", branch=<work branch>)`,
  `git_external(verb="pr_create", base=<base>, head=<work branch>, title="<title>", body="<body>")`,
  `git_external(verb="pr_merge", url=<url>, wait=<seconds>)`. `queued`, `unknown` or `pending` with `message` `completion queued…` is a wait:
  run it again, up to 30 minutes in all, then tell the person.

Then:
```text
git_external(verb="window_open", spec=<id>, specs=["<ids>"])   # already-open by <id> → go on; by another → stop
git_read(verb="window_show")                                   # commands.open
```
While it is open, a PR into `<base>` waits when it changes a file the release also changes;
`git_read(verb="window_check", base=<base>, head=<ref>)` tells beforehand whether one would.

Announce `commands.open` and then `settings.run` as returned and run each yourself; `cq` never does.
Read `run` from `git_read(verb="release_status", spec=<id>, remote="<remote>")`: `cq` has put the
release id where `{id}` was. A command under `templates` is not ready: never run it, nor fill it by
hand; read again with the release known, and if it stays there, stop and report it. `run` `null`
with no `templates.run` is undeclared → ask how the executor runs.

**e. All green** → the actual cost: `specs_external(verb="test_cost", spec=<id>, actual=true,
run=<ref>)` when its reader is declared, else what the executor printed. On `unknown`, fill only
the answered rows; `testCost.actual` takes a complete figure (the executor's, or the human's on a
decision sheet), never `partialTotal`. Write it per row in the
table and stamp `testCost` with `actual`, or, with no `testCost` declared, `verdict: pass`, `by` and
`date`.

**f. A red.** A fault of the executor or of the environment is fixed the way part d brought
the executor in. A fault of the product belongs to the member whose test the red row `covers`:
1. `specs_write(verb="promote", spec=<member>, to="plans")`, a task for the fix in its `## Tasks`, then
   `/quenching-specs execute` and `/quenching-specs conclude`. Its PR enters the integration branch
   with the window open.
2. `git fetch <remote>`. Under `selective`, part a's `promotion_branch` call with `resume=true`, and
   push that branch; under `merge` the fix is already where the tests run.
3. Run again only the rows whose `covers` holds a test of that member. Part c runs first, over that
   subset: the threshold judges it anew.

Never stamp `actual` or `verdict: pass` while a kept row is red.
