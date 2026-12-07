Security: HTML reports refuse rows whose width differs from the declared columns. A table row with an extra cell carried
its value into the report without the barrier checking any source, so a sensitive column could leak through it.
`check_report` now returns a `report.shape` finding for such a row, which no recorded decision releases, and the
renderer emits only the declared columns. See [HTML reports](docs/how-to/html-reports.md#the-barrier).
