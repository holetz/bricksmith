**Fixed**: the portal's Runs screen reads the plan a queued run opened with from its saved record, so a run of part of the
project has its critical path when its queue was opened with a `FingerprintRecorder`; a task's attempts count the starts of every claim, not the highest number of one.
**Changed**: the task detail names what a task releases, apart from what its failure stopped; the table has the class and
weight of each task, and the state figures carry the colour of their bars. See
[Jobs and runs](docs/how-to/jobs-and-runs.md#where-the-critical-path-comes-from).
