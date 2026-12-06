A `MetricView` can take its source from another task's output: `source_output = "orders"` (and a join entry
`{"name", "output", "on"}`) adds the dependency without repeating it in `reads` and resolves to the physical name of
the run's environment, so catalog and schema mappings apply. A literal `source` is unchanged.
