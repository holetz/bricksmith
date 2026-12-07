Retries classify out-of-memory and runs carry a cost ceiling: a task that fails with an out-of-memory error is no longer
retried on the same compute but fails at once as `out of memory` (error code `out_of_memory`) with a diagnosis naming the
compute. `[ops.budgets]` accepts `max_run_cost` and `run_cost_alert_factor`, and `bricksmith.ops.run_cost.check_run_cost`
returns a critical alert above the ceiling and a warning above the estimate times the factor. See
[Jobs and runs](docs/how-to/jobs-and-runs.md#retries-and-out-of-memory-failures) and
[Costs](docs/how-to/costs.md#declare-a-run-cost-ceiling).
