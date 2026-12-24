# /quenching-specs conclude — step 5: Distil, and settle the release obligations

The distillation doctrine lives in
[specs-conclude/distill.md](.agents/quenching/references/specs-conclude/distill.md)
§What crosses, what stays.

**Doctrine of this step.** *`done` distils; `abandoned` does not*: concluding as done mints
by-products into `/docs/` as knowledge the product **adopted**; an abandoned spec harvests at most
what was learned by *not* building it, as `authority: background`, and a decision it *would* have
made never crosses. *What a standard attaches to the merge is settled here, not built as a task* —
a version bump, a changelog entry, a manifest re-stamp. For `abandoned`, writes land in the checkout
holding `<base>`, per
[specs-conclude/abandoned.md](.agents/quenching/references/specs-conclude/abandoned.md)
§Locating the checkout and writing into it.

**Resuming.** Distil: no record, offered once per conclude — offer it; an empty harvest is a valid
answer. Release obligations: the branch diff already carries what the standard requires → report it
satisfied; re-read the standard only if the diff grew.
**Under `autonomous`.** The distillation plan: as step 3 — applied on the work branch for `done`,
declined and named for `abandoned`. The release obligations: `done` — applied on the work branch as
narrated, the standard quoted in the report.

This is the last writing step, and everything it writes lands on the **work branch** for `done` — or, for
`abandoned`, the base checkout (Doctrine of this step). Two things happen here, in this order.

**First, the distillation pass** — the single bridge into `/docs/`, per
[distill.md](.agents/quenching/references/specs-conclude/distill.md)
§The procedure (one confirmation), **branching on the outcome**:

- **`done`** — the full pass over what is *left*: a decision still sitting in `## Design`, a generic
  understanding, a term the spec coined, a follow-up worth its own spec. Most of the harvest was
  already written in step 3 or during execution; **zero to a few is the normal result**.
- **`abandoned`** — **only** a narrow harvest of what was learned by not building it, as
  `authority: background`. Never mint a decision the spec *would* have made. Most abandonments
  distil nothing, and that is the correct result.

One plan, one OK (under `autonomous`, the `autonomous` answer of this step gives it). Every write goes through
[knowledge-add/homes.md](.agents/quenching/references/knowledge-add/homes.md)
§The frontmatter stamp §Updating `index.md` §Enriching the glossary §Self-check. No bundle → skip
silently, landing per the Doctrine of this step: the work branch for `done`, the base checkout for `abandoned`.

**Then settle the release obligations the repo's standards attach to the merge itself.** With an
OKF bundle present, derive which standards the branch diff's own paths answer to — an aggregate in
the shell, never a walk of `/docs/standards/<subject>/` — and read exactly those, per
[align/evidence-doctrine.md](.agents/quenching/references/align/evidence-doctrine.md)
§1 §2. Apply what they require *of the merge* rather than of any one task — a version bumped across
artifacts a standard says must move together, a changelog entry, a manifest re-stamped. A changelog
entry written at a merge goes under `## Unreleased` — or, where the repo's standard names one, into
its own `changelog.d/<id>.md` fragment — never under a version heading: the
`/quenching-git release` flow promotes that section to `## X.Y.Z` and tags with it. This is the
only correct moment for it: the whole branch is written, so what the release *is* is knowable.

Nothing is invented. A repo whose standards attach nothing to a merge gets nothing, silently, and
so does a repo with no bundle. What a standard *does* require is presented as ONE plan with the
standard quoted, taken on one confirmation (or the `autonomous` answer of this step), and committed on the branch as
`conclude release: <what>` (the distillation above as `conclude distil: <what>`; both behind step 2's prefix). A requirement the diff
already satisfies is reported as already done, never redone.

For `abandoned`, **no release obligation is settled** — a version nobody adopted is a claim the
history should not carry. The distillation above still runs.
