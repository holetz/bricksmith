Cost ceiling: `max_run_cost` now bounds a whole `--period` range or load sheet, not each plan (the cost clock starts
once per invocation). A ceiling that is NaN is refused and a measured cost that is NaN stops the run, so neither is
read as "not exceeded". See [Costs](docs/how-to/costs.md).
