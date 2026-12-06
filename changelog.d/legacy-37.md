A `SliceTable` with `period` now refuses, at declaration, a `period_column` that is not declared as `date` in `schema`
(a `string` or `timestamp` column made the `REPLACE WHERE` slice fail late or replace the wrong rows).
