The portal gains the **Jobs** and **Runs** panels. Jobs lists the bundle's Databricks jobs (from `databricks.yml`,
one explicit profile) with their recent runs, schedules and the next run computed from the Quartz expression, and the
failures of the last 24 hours; Run now and Repair are operator writes behind a confirmation that shows the exact
`databricks jobs` command, hidden under `--read-only`. Runs reads the local run history with no workspace: progress,
stuck tasks, a plan-versus-actual timeline with the critical path, and a task table filtered by state and text.
`bricksmith.ops.runlog` adds `RunLogSink` (an event sink appending to `.bricksmith/runlog/events.jsonl`, with an
optional Delta mirror) and `read_runs`; `bricksmith.ops.trace` defines the neutral execution trace any executor can
write to `.bricksmith/traces/`. See [Jobs and runs in the portal](docs/how-to/jobs-and-runs.md).
