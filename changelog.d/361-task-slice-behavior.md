Slice behavior per task: under `[slice]`, every enabled task declares `slice_mode` (`sliceable`, `combines-partitions` or
`not-applicable`) or the graph reports `slice_undeclared`. `run plan` shows the mode, a `combines-partitions` task
reads unfiltered, and its succeeded result is marked `representative: false` in the run report and summary while a
slice other than `all` is in force. See
[Planning, running and replaying tasks](docs/how-to/running.md#how-a-task-behaves-under-a-slice).
