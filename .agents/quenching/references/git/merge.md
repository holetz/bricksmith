# Merging a work branch home — the four strategies, and the caveats each carries

The strategies `/quenching-git merge` offers once a spec's branch is reviewed, what
each buys and costs, and how the worktree that held the work comes down afterward. Read
[conventions.md](.agents/quenching/references/git/conventions.md) first: the read-if-present
rule and the prohibitions bind here too.

## Contents

`components_read(verb="read", path=<this file>)` returns the heading index; `sections=["§X"]` addresses one.

## Merge strategies

<!-- rules -->

Offered by `/quenching-specs conclude`, never chosen for the human. State the trade in one line each.

**Every merge runs in the checkout that already holds the base**, located first and merged
into in place; only the rebase itself runs elsewhere (§Rebase runs where the branch is):

```bash
git worktree list --porcelain                 # which checkout holds <base>
git -C <that path> <the chosen command>
```

**Never `git checkout <base>`.** From inside a worktree it fails outright —
`fatal: '<base>' is already used by worktree at …`, exit 128. `git -C` is one path: from a worktree
it names the main checkout, from the main checkout it names itself. When no checkout holds the base,
`/quenching-specs conclude` says so and stops without merging.

| Strategy | Command | What it buys | What it costs |
| --- | --- | --- | --- |
| **merge commit** *(default)* | `git merge --no-ff plan/<id>-<handle>` | every per-task commit stays on the base branch and every recorded subject resolves from it | one extra commit, and the base branch's history carries the task-level detail |
| **squash** | `git merge --squash plan/<id>-<handle>` then commit | one commit on the base branch; the spec reads as a single change | **the per-task commits live only on the branch** — deleting it leaves every recorded subject resolving to nothing |
| **rebase** | §Rebase runs where the branch is | linear history, per-task commits preserved | rewrites every commit it moves — but a subject is carried along by the rewrite, so the records survive it |
| **fast-forward** | `git merge --ff-only plan/<id>-<handle>` | nothing is rewritten and nothing is added | only possible when the base has not moved |

Whatever is chosen is recorded as `merge: {strategy, subject}` and stated in `## Outcome`.

**Prove the merge before recording it**, under every strategy but squash, whose branch never
becomes an ancestor of the base. The command must print the branch; exit 0 alone proves nothing:

```bash
git branch --merged <base> --list <branch>
```

### Rebase runs where the branch is

<!-- rules -->

`git rebase <base> <branch>` in the base's checkout switches that checkout to the branch, and the
fast-forward that follows answers `Already up to date.` while the base stays put; with the branch
in a worktree it fails outright (exit 128). So rebase in the branch's own worktree and
fast-forward in the base's checkout.

The worktree list shows the branch in no checkout → take a slot for it first, and use the `path` it
returns as `<the branch's worktree>`; `shared.git.worktreeGuard` denies a raw `git worktree add`.

```text
git_write(verb="worktree_acquire", branch=<branch>, base=<base>, session=<session>)
```

A refusal (every slot held, a rebase of this branch still open in another worktree, a base the
remote does not have) is reported with its message and stops the merge. Then, stopping at the first
failure:

```bash
git -C <the branch's worktree> rebase <base>
git -C <the base's checkout> merge --ff-only <branch>
```

A conflict leaves the rebase open in that worktree, and a slot stays held: name its path to
`/quenching-git conflict-resolve`, then run the merge again. The new run finds the branch in that
worktree and takes no second slot.

Known limit: a merge run again while that rebase is still open is refused, and the refusal can leave
one more free slot behind, clean and without its lock. `worktree_acquire` takes it like any free slot.

### When there is no merge commit to name

<!-- rules -->

`fast-forward` and `rebase` create none, so the record carries an explicit none rather than a
fabricated pointer:

```yaml
merge:
  strategy: fast-forward
  subject: none — fast-forward creates no merge commit; the branch's commits ARE the
    base branch's history
```

`specs_read(verb="validate")` reports the mismatched cases both ways — an
anchorless strategy carrying a real subject, and a merge-producing strategy carrying an explicit
none (`sp-bad-merge`).

### The squash caveat

<!-- rules -->

**The per-task commits survive only on the
branch.** So when squash is chosen, `/quenching-git merge` offers **not** to delete the branch, and says
why: deleting it turns every `subject:` field in the archived spec into a reference that resolves to
nothing.

### Source branch deletion is a separate offer

<!-- rules -->

Provider PR creation preserves the source branch by default. GitHub and Azure deletion are separate
choices made only after the source branch, the PR and the effect on recorded task subjects have been
shown; Azure includes `--delete-source-branch true` only when that choice is confirmed. A spec whose
task subjects still resolve from that branch must keep it, especially after a squash merge.

### The worktree is removed after a successful merge

<!-- rules -->

Once the merge exits 0,
`/quenching-git merge` removes the worktree — from the base's checkout, because nothing removes the tree
it is standing in:

```bash
git -C <the base's checkout> worktree remove <the worktree path>
```

**Never `--force`.** `git worktree remove` refuses a tree holding modified or untracked files on
its own (`contains modified or untracked files`, exit 128), so no prompt is added. A refusal is
reported with the path and git's own output, and the worktree stays.

Three bounds: only after a merge verified at exit 0, never for an abandoned spec, and it does
**not** delete the branch — that stays the separate offer it already was. A worktree **slot** is
never removed: `specs_write(verb="reconcile", write=true)` releases it (detached at the remote base, unlocked, its
caches kept) — see [isolation.md](isolation.md) §Worktrees are slots. When the spec was archived
before the merge's own `reconcile` (an earlier `push` or `record` archived it), `reconcile` returns no
row and the slot stays locked to the merged branch: `git_write(verb="worktree_release", path=<slot>, branch=<the merged branch>)` frees it: `branch` is what proves which
slot is meant, so never drop it, and a slot that moved to another branch since is refused. The same call frees the slot a rebase took, which is locked under the
branch's name instead of a spec id.
`git_write(verb="worktree_retire")` is the wrong verb for a slot — it removes a worktree and refuses the slot's
lock.
