# Review context

This repository keeps its standards in `/docs/standards/` and its vocabulary in `/docs/glossary.md`.

When reviewing a change, read `/docs/standards/index.md` and apply every standard whose
`resource:` covers a changed file; cite the standard's path in each finding. When a change
contradicts a standard, say which one and why.

For Python and Spark code, apply the code standards on every changed file:

- [Spark performance](docs/standards/code/spark-performance.md) — flag joins before filters, driver collects,
  counts between steps, a DataFrame merged into several tables without being materialized, and table layouts
  that ignore the readers' filters.
- [Code conventions](docs/standards/code/conventions.md) — task layout, light imports, no hard-coded environment.
- [AI coding guidelines](docs/standards/code/ai-coding.md) — weakened checks, invented APIs, real data in tests.
- [Validation](docs/standards/code/validation.md) — a fix without a failing-first test, a red gate, an unrecorded
  unproven claim.
- [Delta and Unity Catalog pitfalls](docs/standards/code/delta-pitfalls.md) — deep clone used as a rename, a policy
  attached to a table other jobs time travel or clone, a column dropped without column mapping planned.

_Seeded by `cq deploy`; this file is yours to edit._
