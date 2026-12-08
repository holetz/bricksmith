The durable-queue worker now enforces the run cost ceiling. `run_worker` takes `cost_ceiling` and a `measured_cost`
callable (and a `notifier`): once the measured cost exceeds the ceiling the worker claims nothing more, the
`run_cost_ceiling` alert goes through the notifier, and `WorkerSummary.stopped` reads `cost ceiling of N reached`; the
unfinished rows wait for a restart. See [Declare a run cost ceiling](docs/how-to/costs.md#declare-a-run-cost-ceiling).
