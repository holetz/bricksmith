Comparison mismatch breakdown: `compare(..., breakdown_limit=n)` groups each column's mismatching rows by their
`(left, right)` value pair, and `report.column_breakdown(column, limit)` returns the most frequent groups with the
signed delta, the count and a few sample keys, identical on Spark and on row lists. See
[Data quality](docs/how-to/quality.md#mismatch-breakdown-opt-in).
