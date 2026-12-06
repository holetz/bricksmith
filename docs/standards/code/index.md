# Code standards

- [Spark performance](spark-performance.md) — filter before joining, keep data off the driver, no counts between
  steps, materialize before several MERGEs, lay tables out for the readers' filters.
- [Code conventions](conventions.md) — task layout, light imports, no hard-coded environment, typing and errors.
- [AI coding guidelines](ai-coding.md) — small proven changes, no weakened checks, synthetic data, verified APIs.
- [Validation](validation.md) — the gate, failing-first tests on synthetic DataFrames, previews and live proofs.
- [Delta and Unity Catalog pitfalls](delta-pitfalls.md) — rename versus deep clone, policies versus time travel and
  clones, column mapping before dropping a column.
