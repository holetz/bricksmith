`run apply` starts ready tasks by longest remaining path, estimated from the project's run log (median of recent
successful durations; plan order without a log), and `--max-weight N` bounds the total `ops` weight of running tasks
(a task heavier than the limit runs alone). `run_plan` takes the same `durations=` and `max_weight=`; the estimates
come from `bricksmith.runner.schedule`. See [Planning, running and replaying tasks](docs/how-to/running.md).
