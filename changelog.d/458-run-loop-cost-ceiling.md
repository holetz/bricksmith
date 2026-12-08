The run loop now enforces the `[ops.budgets] max_run_cost` ceiling. `run_plan` takes `cost_ceiling` and a
`measured_cost` callable: once the measured cost exceeds the ceiling no task starts, the pending tasks end `not-run`
with `cost ceiling of N reached`, and the `run_cost_ceiling` alert goes through the run's notifier. `run apply --rate
PER_HOUR` measures the cost as elapsed time times the rate and fails a run the ceiling stopped; without `--rate` a
declared ceiling is reported as not enforced. See [Stop a run on its cost ceiling](docs/how-to/jobs-and-runs.md#stop-a-run-on-its-cost-ceiling).
