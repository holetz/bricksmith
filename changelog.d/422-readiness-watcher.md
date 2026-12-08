A **readiness watcher** follows a period's inputs on a schedule: `bricksmith ops watch --table T --period P [--slice S]`
evaluates the `[[ops.inputs]]` once (a table name may carry `{period}` and `{slice}`, an input may declare a `slice`),
appends a row to an append-only Delta state table only when a scope's state (`ready`, `waiting`, `unavailable`) changes,
notifies once per transition and prints the command that opens the run. It never starts a run by default:
`[ops.watcher] mode = "notify"` is the default, and only `mode = "start"` runs the declared command (as an argument list,
once, on the transition to `ready`). `ops watch-history` lists the recorded transitions.
