SQL objects take part in the task graph. Discovery reads the literal SQL of `View`, `MaterializedView`, `SqlFunction` and
the literal `source` of a `MetricView` without running it: a table the SQL reads that another task produces and the task does
not declare is `sql_undeclared_read` (an error; the graph still orders the tasks), and a literal spelling of a name that the
catalog and schema mappings change is `sql_hardcoded_physical` (a warning). `{{ref:<name>}}` in SQL text names a task output
or single-output task, adds the data edge and is replaced at run time with the physical name of the current target
(`sql_unknown_ref` for an unknown name). See [Views, functions and metric views](docs/how-to/writes.md#views-functions-and-metric-views).
