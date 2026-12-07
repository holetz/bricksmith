Queue workers bound each task attempt by a ceiling measured from the run log and retry a timed-out task only after
its attempt provably stopped: `run_worker(..., ceilings=TaskCeilings.from_history(...), cancel=...)` uses the 95th
percentile times a factor only with enough samples (an intermediate floor otherwise), raises the ceiling on every new
attempt, fails the task `task_timeout` after its last attempt, and exits the worker process with
`EXIT_TASK_STILL_RUNNING` (75) when a cancelled task does not stop. See
[Task ceilings and a single writer after a timeout](docs/how-to/running.md#task-ceilings-and-a-single-writer-after-a-timeout).
