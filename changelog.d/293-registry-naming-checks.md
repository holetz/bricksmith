`bricksmith registry check --project <root>` also checks the task graph offline: naming rules on output and column names,
`registry.type_mismatch`, `registry.column_unregistered` (warning), `registry.type_conflict` across tables,
`naming.redundant_word` and `registry.reference_unknown`. A `Table` schema entry can reference the registry
(`{"registry": True}` or a column name) and inherits its type and comment when written with a registry. See
[Registry and naming checks](docs/how-to/registry.md#check-the-task-graph).
