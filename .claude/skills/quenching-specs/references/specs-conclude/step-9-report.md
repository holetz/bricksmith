# /quenching-specs conclude — step 9: Report

**When this run's input carried `autonomous`, skip the read below and the mold with it** — a conductor presents the report, not this run; return the content in the fixed shape the caller specified. Otherwise:

```text
components_read(verb="read", path=".agents/quenching/references/specs-develop/report-mold.md", sections=["§The report mold", "§The residual sheet"], rules_only=true)
```

Emit §The report mold. The single-spec header line carries the locator, its phase (`plans` until the
post-merge close, `archive` after it) and the outcome; three
body blocks:

1. **At close** — fixed. Task progress, `reviewed`, `branch`, the OKR contribution or why none by
   `when` (if `status` has `objectives`); if abandoned, branch fate.
2. **The review** — fixed. What it found and what was done about it, the docs written in step 3 and
   step 5, **what the sweep captured in step 6** — the ids it opened and the candidate it declined,
   with the reason — and what the pre-merge gate returned. §Quoting a tool's own output governs the gate's
   result, which means **a check that came back inconclusive is named as such, never counted as
   passed**. Close the block with one line on **target acceptance** — whether the change was
   exercised where it lands, apart from the local gate: `Target acceptance: verified (<what ran,
   where>)`, `not performed (<why>)` or `n/a (<why nothing lands outside the gate>)`. A green gate
   proves this checkout, never a deployed target, a real session or the provider, so it never
   stands in for `verified`.
3. **§The residual sheet** — optional, the body's last block. Every residual that asks the human
   for an action or a decision is one `D<n>` with option A recommended, its reasoning and the exact
   next command: an unresolved `## Discoveries` line (easiest to lose at exactly this moment), a
   residual `## Open Decisions` entry, the PR waiting for `/quenching-git pr-create` or
   `/quenching-git merge`, a spec the sweep captured that waits for a go, a target acceptance
   `not performed`, and after the merge a `needs-human` row of step 8 or the owed
   `/quenching-git cleanup`. Under `autonomous` the content returned to the caller carries the same
   items as compact `NOTE: needs-human: D1 …` lines, per
   [questions.md](.agents/quenching/references/specs-develop/questions.md) §The residual sheet.

Print §The session-size line before the block — `components_read(verb="session_context", transcript=<session id>)`, read once; exit 1 turns the `→` line into a recommendation to run that handoff **in a new session**, exit 0 and 2 leave it an offer.

Close on §The next-step block, its recommended line naming step 7's handoff — `/quenching-git pr-create`
or `/quenching-git merge`, whichever was recommended, or `/quenching-specs develop <id>` when
block 3 has rows and that needs settling first; with block 3 printed, the `→` line is its D1 option
A, and the sheet ends the turn.
