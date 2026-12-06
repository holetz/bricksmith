Column rename plan: `bricksmith schema rename-columns MAP` orders, per table, the column-mapping upgrade, the key,
check and foreign-key drops, the renames (nested fields first) and the re-adds; `--rehearse` runs them on shallow
clones in a scratch schema, and `--apply` refuses without a passing rehearsal against the current schema, records
each table's restore version and verifies columns and row counts, resuming from its journal after a failure.
`bricksmith schema rename-codemod MAP` rewrites renamed columns in the files that name a mapped table and leaves
ambiguous files untouched.
