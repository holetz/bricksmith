**Fixed**: every event a queue worker emits reaches its sink, whether `events` is a sink or a `RunEvents`; with a startup record,
the first raised `TypeError` after the claim, and the second lost the task events. `run_plan` and `run_launcher` take both
forms too, and a `RunEvents` made for another run or plan is refused. **Added**: `WorkerSummary.sink_failures` counts the
events that were not fully delivered, and one warning on the `bricksmith.events` logger gives the first reason. See
[Measuring worker startup by phase](docs/how-to/running.md#measuring-worker-startup-by-phase).
