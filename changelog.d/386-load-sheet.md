Load sheets: `run plan --sheet` lists per task the periods asked, fresh and to build (a period is fresh only when its
rows exist, its newest write covered the whole slice at a clean revision with no change since in the task file, and no
input changed after it), an estimate from the run log, a ceiling (`--margin`, `--budget`) and a verdict `run`,
`reduce` or `do-not-run`. `run apply --sheet` runs the saved plans with fresh periods skipped and starts no task after
the ceiling. Every runner write now records its `period` and `slice` in its provenance, and
`bricksmith.storage.provenance.read_history` lists a table's writes. See
[Planning, running and replaying tasks](docs/how-to/running.md#load-sheets).
