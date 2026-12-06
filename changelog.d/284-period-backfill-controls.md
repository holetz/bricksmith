Period backfill controls. A `SliceTable` can declare `period_start`, and a plan for a period that ends before it is
refused (`period_before_start`). `--skip-present` (with `--force` to override) on `run plan`, `run apply` and the
deployed entrypoint plans a period whose slice already has rows as `skip`, reading the table and writing nothing.
`--batch N` groups a `--period first..last` range into `ceil(periods / N)` plans, each period running oldest first.
`bricksmith run gaps --period FIRST..LAST` lists the periods with no rows. See [Planning, running and replaying tasks](docs/how-to/running.md#backfill-controls).
