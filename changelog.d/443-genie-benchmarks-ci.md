Genie agent benchmarks run in CI and on a schedule, with results in a table. Stored benchmark runs keep each question's
assessment, reasons, generated SQL and manual flag plus the run's revision, target and mode (`--revision`, `--target`
on `bundle genie-test` and `genie-rehearse`); a question whose result ended `EVALUATION_FAILED` fails and
`NEEDS_REVIEW` is reported apart, never as a pass. The `benchmarks` usage table gains the columns `assessment`,
`reasons`, `sql`, `manual`, `mode`, `revision`, `target` and `regression` (add them to an existing table before its next
run) and `usage_run_benchmarks` for a scheduled production run. The template ships `genie-benchmarks.yml`, which
rehearses only the agents a pull request affects. Both commands accept an explicit workspace host as well as a profile.
Agent-mode grading stays unproven: the public API grades chat mode only. See
[Genie spaces as code](docs/how-to/genie-spaces.md).
