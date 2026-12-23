### 8. Close on a recommendation, and report
Compare the stage step 7 returned with the one the pass expected. On a divergence, name it and
re-enter at step 3 from the real stage.

Then close by track. The close weighs the spec's scope and risk; a token estimate takes no part in
it.

- **Simple track and declared autonomy:** with `ready` proved by step 7 and `approved` unset, stamp
  `specs_write(verb="record", spec=<id>, name="approved", by="session")`, or
  `by="orchestrator-forced"` when the input says `autonomous`. Always pass `by`: a record without it
  reads as a human's.
- **Complex track:** present one decision sheet (§Approval). Option A is the move the signals of
  [questions.md](.agents/quenching/references/specs-develop/questions.md) §Refine argue for, with the
  signal in its text: approve, refine with the lens named, or stop. Approve stamps
  `specs_write(verb="record", spec=<id>, name="approved", by="human-in-context")`. Refine also
  authorizes the new `complexity` if the depth grew, and the pass re-enters at step 3 over what is
  already written. When refine already ran, recommend approving and name what it settled.

A sub-agent under a conductor returns the sheet's content, and the conductor presents it.

**Report.** Under `autonomous`, return the content in the fixed shape the caller specified.
Otherwise load the mold and emit it, with the stage **after** the pass in the header line:

```text
components_read(verb="read", path=".agents/quenching/references/specs-develop/report-mold.md", sections=["§The report mold"], rules_only=true)
```

1. **The pass** — fixed. The spec's URL from step 1; the stages that ran, and whether refine ran or
   was left to the recommendation; the track; how many questions were asked, and how many answers
   came from evidence with an assumption named; what refine overturned; the `approved` stamp and its
   `by`, on a line of its own; the sections edited; the surface group's task count, where step 3d
   ran; the records stamped; the offers and whether each was taken; the stage before and after.
2. **Parked into `## Discoveries`** — optional, every line **quoted**.

Print §The session-size line before the block — `components_read(verb="session_context", transcript=<session id>)`, read once.

Close on §The next-step block: `/quenching-git branch <id>` once `approved` is stamped, the natural
moment to isolate; `/quenching-specs execute <id>` to build; or `/quenching-specs develop <id>` to
refine a spec that is already `ready`.
**Done when:** the pass closed or re-entered, and the summary is shown.
