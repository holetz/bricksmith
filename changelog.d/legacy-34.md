Governance applies the `masks` and `row_filter` a `Table` declares instead of reporting them as unavailable. A value is a
function or `function(col, col)`; the planner renders `ALTER COLUMN ... SET MASK` (with `USING COLUMNS`) and
`SET ROW FILTER ... ON (...)`, compares them with the function read from `information_schema.column_masks` and
`row_filters`, and replaces a different one. Undeclared masks and filters stay external and are never dropped; views,
schemas and catalogs keep the control `unavailable`.
