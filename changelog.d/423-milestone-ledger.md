A **milestone ledger** records who declared each stage of a periodic run: `bricksmith.runner.milestones` appends one
entry per declaration (period, milestone, author, time, evidence) and cancels one only by appending an `undo` that names
it; `DeltaMilestoneLedger` keeps the entries in a `delta.appendOnly` table and refuses an existing table without it.
`freeze_plan(..., milestones=)` and `run_plan(..., milestones=)` refuse to open a queue or start a run while a required
milestone does not stand, naming every missing one, and `bricksmith milestone declare|undo|status` previews unless
`--apply` (`status --require` exits 4 on a missing milestone).
