Deterministic failures (a permission the identity lacks, an unresolved column, a not-null or length violation) now fail
on their first attempt with `deterministic_error`; a project adds conditions with `[run] deterministic_errors`. A queue
task whose claim is lost twice becomes `suspect` and runs alone once, `AttemptBudget` bounds claims per task and per run,
and the reaper releases dead workers' claims and closes their run records as `abandoned`. New commands:
`bricksmith queue status [--reap]` and `bricksmith queue reopen --failed --blocked [--apply]`. See
[Deterministic failures, suspect tasks and attempt budgets](docs/how-to/running.md#deterministic-failures-suspect-tasks-and-attempt-budgets).
